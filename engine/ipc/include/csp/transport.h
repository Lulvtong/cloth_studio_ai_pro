#pragma once

#include <cstdint>
#include <memory>
#include <string>
#include <vector>

#include "csp/protocol.h"

namespace csp::ipc {

enum class ReadStatus { Message, Timeout, Closed, Error };

class Transport {
public:
    virtual ~Transport() = default;
    virtual ReadStatus read_message(RawFrame& out, int timeout_ms, std::string& error) = 0;
    virtual bool write_bytes(const uint8_t* data, size_t len, std::string& error) = 0;
    virtual void close() = 0;
};

bool send_frame(Transport& t, Header header, const std::string& json,
                const std::vector<uint8_t>& binary, std::string& error);

std::unique_ptr<Transport> server_accept(const std::string& channel, int timeout_ms,
                                         std::string& error);
std::unique_ptr<Transport> client_connect(const std::string& channel, int timeout_ms,
                                          std::string& error);

}  // namespace csp::ipc
