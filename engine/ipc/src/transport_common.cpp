#include "csp/transport.h"

namespace csp::ipc {

bool send_frame(Transport& t, Header header, const std::string& json,
                const std::vector<uint8_t>& binary, std::string& error) {
    const uint32_t json_len = static_cast<uint32_t>(json.size());
    const uint32_t binary_len = static_cast<uint32_t>(binary.size());
    if (static_cast<uint64_t>(json_len) + binary_len > kDefaultMaxPayloadBytes) {
        error = "outgoing payload exceeds 256 MiB limit";
        return false;
    }
    std::vector<uint8_t> bytes = encode_frame(header, json, binary);
    return t.write_bytes(bytes.data(), bytes.size(), error);
}

}  // namespace csp::ipc
