#include "csp/transport.h"

#ifndef _WIN32

#include <cerrno>
#include <chrono>
#include <cstring>
#include <poll.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <thread>
#include <unistd.h>

namespace csp::ipc {
namespace {

bool recv_exact(int fd, uint8_t* buf, size_t len) {
    size_t got = 0;
    while (got < len) {
        ssize_t n = ::recv(fd, buf + got, len - got, 0);
        if (n > 0) {
            got += static_cast<size_t>(n);
        } else if (n == 0) {
            return false;
        } else if (errno == EINTR) {
            continue;
        } else {
            return false;
        }
    }
    return true;
}

class UnixTransport : public Transport {
public:
    explicit UnixTransport(int fd) : fd_(fd) {
        timeval tv{};
        tv.tv_sec = 8;
        tv.tv_usec = 0;
        setsockopt(fd_, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        setsockopt(fd_, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    }
    ~UnixTransport() override { close(); }

    ReadStatus read_message(RawFrame& out, int timeout_ms, std::string& error) override {
        if (fd_ < 0) return ReadStatus::Closed;
        pollfd pfd{};
        pfd.fd = fd_;
        pfd.events = POLLIN;
        int pr = 0;
        do {
            pr = ::poll(&pfd, 1, timeout_ms);
        } while (pr < 0 && errno == EINTR);
        if (pr == 0) return ReadStatus::Timeout;
        if (pr < 0) {
            error = std::string("poll failed: ") + std::strerror(errno);
            return ReadStatus::Error;
        }
        if (pfd.revents & (POLLERR | POLLNVAL)) {
            return ReadStatus::Closed;
        }
        if (!(pfd.revents & POLLIN)) {
            if (pfd.revents & POLLHUP) return ReadStatus::Closed;
            return ReadStatus::Timeout;
        }
        uint8_t hbuf[kHeaderSize];
        if (!recv_exact(fd_, hbuf, kHeaderSize)) {
            // EOF or timeout while reading a partial header.
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                error = "timed out reading frame header";
                return ReadStatus::Error;
            }
            return ReadStatus::Closed;
        }
        Header header;
        if (!read_header_le(hbuf, kHeaderSize, header, error)) {
            return ReadStatus::Error;
        }
        const uint64_t total = static_cast<uint64_t>(header.json_len) + header.binary_len;
        if (total > kDefaultMaxPayloadBytes) {
            error = "frame payload exceeds 256 MiB limit";
            return ReadStatus::Error;
        }
        std::vector<uint8_t> body(static_cast<size_t>(total));
        if (!body.empty() && !recv_exact(fd_, body.data(), body.size())) {
            return ReadStatus::Closed;
        }
        if (!decode_body(body.data(), body.size(), header, out, error)) {
            return ReadStatus::Error;
        }
        return ReadStatus::Message;
    }

    bool write_bytes(const uint8_t* data, size_t len, std::string& error) override {
        if (fd_ < 0) {
            error = "socket closed";
            return false;
        }
        size_t sent = 0;
        while (sent < len) {
            ssize_t n = ::send(fd_, data + sent, len - sent, MSG_NOSIGNAL);
            if (n > 0) {
                sent += static_cast<size_t>(n);
            } else if (n < 0 && errno == EINTR) {
                continue;
            } else {
                error = std::string("send failed: ") + std::strerror(errno);
                return false;
            }
        }
        return true;
    }

    void close() override {
        if (fd_ >= 0) {
            ::close(fd_);
            fd_ = -1;
        }
    }

private:
    int fd_ = -1;
};

int make_bound_listener(const std::string& channel, std::string& error) {
    if (channel.size() >= sizeof(sockaddr_un::sun_path)) {
        error = "unix socket path too long";
        return -1;
    }
    int fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) {
        error = std::string("socket failed: ") + std::strerror(errno);
        return -1;
    }
    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    std::strncpy(addr.sun_path, channel.c_str(), sizeof(addr.sun_path) - 1);
    ::unlink(channel.c_str());
    if (::bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) < 0) {
        error = std::string("bind failed: ") + std::strerror(errno);
        ::close(fd);
        return -1;
    }
    if (::listen(fd, 1) < 0) {
        error = std::string("listen failed: ") + std::strerror(errno);
        ::close(fd);
        return -1;
    }
    return fd;
}

}  // namespace

std::unique_ptr<Transport> server_accept(const std::string& channel, int timeout_ms,
                                         std::string& error) {
    int lfd = make_bound_listener(channel, error);
    if (lfd < 0) return nullptr;
    auto start = std::chrono::steady_clock::now();
    for (;;) {
        int remain = timeout_ms;
        if (timeout_ms > 0) {
            auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
                               std::chrono::steady_clock::now() - start)
                               .count();
            remain = timeout_ms - static_cast<int>(elapsed);
            if (remain <= 0) {
                ::close(lfd);
                ::unlink(channel.c_str());
                error = "timed out waiting for client connection";
                return nullptr;
            }
        }
        pollfd pfd{};
        pfd.fd = lfd;
        pfd.events = POLLIN;
        int pr = ::poll(&pfd, 1, remain);
        if (pr < 0 && errno == EINTR) continue;
        if (pr < 0) {
            error = std::string("poll accept failed: ") + std::strerror(errno);
            ::close(lfd);
            ::unlink(channel.c_str());
            return nullptr;
        }
        if (pr == 0) continue;
        int cfd = ::accept(lfd, nullptr, nullptr);
        if (cfd < 0) {
            if (errno == EINTR) continue;
            error = std::string("accept failed: ") + std::strerror(errno);
            ::close(lfd);
            ::unlink(channel.c_str());
            return nullptr;
        }
        ::close(lfd);
        ::unlink(channel.c_str());
        return std::make_unique<UnixTransport>(cfd);
    }
}

std::unique_ptr<Transport> client_connect(const std::string& channel, int timeout_ms,
                                          std::string& error) {
    auto start = std::chrono::steady_clock::now();
    for (;;) {
        int fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
        if (fd < 0) {
            error = std::string("socket failed: ") + std::strerror(errno);
            return nullptr;
        }
        sockaddr_un addr{};
        addr.sun_family = AF_UNIX;
        if (channel.size() >= sizeof(addr.sun_path)) {
            error = "unix socket path too long";
            ::close(fd);
            return nullptr;
        }
        std::strncpy(addr.sun_path, channel.c_str(), sizeof(addr.sun_path) - 1);
        if (::connect(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) == 0) {
            return std::make_unique<UnixTransport>(fd);
        }
        ::close(fd);
        auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
                           std::chrono::steady_clock::now() - start)
                           .count();
        if (elapsed >= timeout_ms) {
            error = std::string("connect failed: ") + std::strerror(errno);
            return nullptr;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(30));
    }
}

}  // namespace csp::ipc

#endif  // !_WIN32
