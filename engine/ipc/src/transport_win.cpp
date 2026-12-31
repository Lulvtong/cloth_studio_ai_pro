#include "csp/transport.h"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <chrono>
#include <cstring>
#include <thread>

namespace csp::ipc {
namespace {

std::wstring utf8_to_wide(const std::string& s) {
    if (s.empty()) return {};
    int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), static_cast<int>(s.size()), nullptr, 0);
    if (n <= 0) return {};
    std::wstring w(static_cast<size_t>(n), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.c_str(), static_cast<int>(s.size()), w.data(), n);
    return w;
}

std::wstring pipe_name_from_channel(const std::string& channel) {
    std::wstring w = utf8_to_wide(channel);
    const std::wstring prefix = L"\\\\.\\pipe\\";
    if (w.rfind(prefix, 0) == 0) return w;
    return prefix + w;
}

class WinPipeTransport : public Transport {
public:
    explicit WinPipeTransport(HANDLE h) : handle_(h) {}
    ~WinPipeTransport() override { close(); }

    ReadStatus read_message(RawFrame& out, int timeout_ms, std::string& error) override {
        if (handle_ == INVALID_HANDLE_VALUE) return ReadStatus::Closed;
        auto start = std::chrono::steady_clock::now();
        for (;;) {
            DWORD avail = 0;
            if (!PeekNamedPipe(handle_, nullptr, 0, nullptr, &avail, nullptr)) {
                DWORD e = GetLastError();
                if (e == ERROR_BROKEN_PIPE || e == ERROR_PIPE_NOT_CONNECTED || e == ERROR_INVALID_HANDLE) {
                    return ReadStatus::Closed;
                }
                error = "PeekNamedPipe failed with Win32 error " + std::to_string(e);
                return ReadStatus::Error;
            }
            if (avail > 0) break;
            if (timeout_ms == 0) return ReadStatus::Timeout;
            auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
                               std::chrono::steady_clock::now() - start)
                               .count();
            if (timeout_ms > 0 && elapsed >= timeout_ms) return ReadStatus::Timeout;
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        uint8_t hbuf[kHeaderSize];
        bool closed = false;
        if (!read_exact(hbuf, kHeaderSize, error, closed)) {
            return closed ? ReadStatus::Closed : ReadStatus::Error;
        }
        Header header;
        if (!read_header_le(hbuf, kHeaderSize, header, error)) return ReadStatus::Error;
        const uint64_t total = static_cast<uint64_t>(header.json_len) + header.binary_len;
        if (total > kDefaultMaxPayloadBytes) {
            error = "frame payload exceeds 256 MiB limit";
            return ReadStatus::Error;
        }
        std::vector<uint8_t> body(static_cast<size_t>(total));
        if (!body.empty() && !read_exact(body.data(), body.size(), error, closed)) {
            return closed ? ReadStatus::Closed : ReadStatus::Error;
        }
        if (!decode_body(body.data(), body.size(), header, out, error)) return ReadStatus::Error;
        return ReadStatus::Message;
    }

    bool write_bytes(const uint8_t* data, size_t len, std::string& error) override {
        if (handle_ == INVALID_HANDLE_VALUE) {
            error = "pipe closed";
            return false;
        }
        size_t sent = 0;
        while (sent < len) {
            DWORD chunk = static_cast<DWORD>(std::min<size_t>(len - sent, 1u << 20));
            DWORD written = 0;
            if (!WriteFile(handle_, data + sent, chunk, &written, nullptr)) {
                DWORD e = GetLastError();
                error = "WriteFile failed with Win32 error " + std::to_string(e);
                return false;
            }
            if (written == 0) {
                error = "WriteFile wrote 0 bytes";
                return false;
            }
            sent += written;
        }
        return true;
    }

    void close() override {
        if (handle_ != INVALID_HANDLE_VALUE) {
            CloseHandle(handle_);
            handle_ = INVALID_HANDLE_VALUE;
        }
    }

private:
    bool read_exact(uint8_t* buf, size_t n, std::string& error, bool& closed) {
        size_t got = 0;
        while (got < n) {
            DWORD chunk = static_cast<DWORD>(std::min<size_t>(n - got, 1u << 20));
            DWORD bytes = 0;
            if (!ReadFile(handle_, buf + got, chunk, &bytes, nullptr)) {
                DWORD e = GetLastError();
                if (e == ERROR_BROKEN_PIPE || e == ERROR_PIPE_NOT_CONNECTED || e == ERROR_HANDLE_EOF) {
                    closed = true;
                    return false;
                }
                error = "ReadFile failed with Win32 error " + std::to_string(e);
                return false;
            }
            if (bytes == 0) {
                closed = true;
                return false;
            }
            got += bytes;
        }
        return true;
    }

    HANDLE handle_ = INVALID_HANDLE_VALUE;
};

}  // namespace

std::unique_ptr<Transport> server_accept(const std::string& channel, int /*timeout_ms*/,
                                         std::string& error) {
    const std::wstring wname = pipe_name_from_channel(channel);
    HANDLE h = CreateNamedPipeW(wname.c_str(), PIPE_ACCESS_DUPLEX,
                                PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
                                1, 1 << 20, 1 << 20, 0, nullptr);
    if (h == INVALID_HANDLE_VALUE) {
        error = "CreateNamedPipeW failed with Win32 error " + std::to_string(GetLastError());
        return nullptr;
    }
    BOOL ok = ConnectNamedPipe(h, nullptr);
    if (!ok) {
        DWORD e = GetLastError();
        if (e != ERROR_PIPE_CONNECTED) {
            CloseHandle(h);
            error = "ConnectNamedPipe failed with Win32 error " + std::to_string(e);
            return nullptr;
        }
    }
    return std::make_unique<WinPipeTransport>(h);
}

std::unique_ptr<Transport> client_connect(const std::string& channel, int timeout_ms,
                                          std::string& error) {
    const std::wstring wname = pipe_name_from_channel(channel);
    auto start = std::chrono::steady_clock::now();
    for (;;) {
        HANDLE h = CreateFileW(wname.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr,
                               OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (h != INVALID_HANDLE_VALUE) {
            return std::make_unique<WinPipeTransport>(h);
        }
        DWORD e = GetLastError();
        auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
                           std::chrono::steady_clock::now() - start)
                           .count();
        if (elapsed >= timeout_ms) {
            error = "CreateFileW on pipe failed with Win32 error " + std::to_string(e);
            return nullptr;
        }
        if (e == ERROR_PIPE_BUSY) {
            WaitNamedPipeW(wname.c_str(), 50);
        } else {
            std::this_thread::sleep_for(std::chrono::milliseconds(30));
        }
    }
}

}  // namespace csp::ipc

#endif  // _WIN32
