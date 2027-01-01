#pragma once

#include <cstdint>
#include <string>
#include <vector>

#include "csp/version.h"

namespace csp {

inline constexpr char kFrameMagic[4] = {'C', 'S', 'P', '1'};
inline constexpr size_t kHeaderSize = 32;

enum class MsgType : uint16_t {
    HELLO = 1,
    CAPABILITIES = 2,
    CREATE_SCENE = 10,
    SCENE_CREATED = 11,
    SET_SIMULATION = 12,
    CONFIG_APPLIED = 13,
    UPDATE_COLLIDERS = 14,
    COLLIDERS_UPDATED = 15,
    UPDATE_COLLIDER_TRANSFORMS = 16,
    COLLIDER_TRANSFORMS_UPDATED = 17,
    UPDATE_COLLIDER_DEFORM = 18,
    COLLIDER_DEFORM_UPDATED = 19,
    START = 20,
    CONTROL = 21,
    COMMAND_ACK = 22,
    STATE = 23,
    PROGRESS = 24,
    UPDATE_PIN_TARGETS = 25,
    PIN_TARGETS_UPDATED = 26,
    FRAME_RESULT = 30,
    BAKE = 40,
    BAKE_DONE = 41,
    BAKE_CANCEL = 42,
    INVERSE_FIT = 60,
    WARNING = 50,
    ERROR = 51,
    SHUTDOWN = 99
};

constexpr uint16_t kFlagResponse = 1u << 0;
constexpr uint16_t kFlagError = 1u << 1;
constexpr uint16_t kFlagBinaryCompressed = 1u << 2;

struct Header {
    uint16_t protocol_major = kProtocolMajor;
    uint16_t protocol_minor = kProtocolMinor;
    uint16_t msg_type = 0;
    uint16_t flags = 0;
    uint32_t request_id = 0;
    uint32_t json_len = 0;
    uint32_t binary_len = 0;
    uint32_t sequence = 0;
    uint32_t crc32 = 0;
};

struct RawFrame {
    Header header;
    std::vector<uint8_t> json_bytes;
    std::vector<uint8_t> binary;
};

uint32_t crc32(const void* data, size_t len, uint32_t seed = 0);

bool msg_type_from_name(const std::string& name, uint16_t& code);
std::string msg_type_name(uint16_t code);
bool is_control_name(const std::string& name);

void write_header_le(const Header& h, uint8_t* out);
bool read_header_le(const uint8_t* in, size_t len, Header& h, std::string& err);

std::vector<uint8_t> encode_frame(const Header& header, const std::string& json,
                                  const std::vector<uint8_t>& binary);
bool decode_body(const uint8_t* body, size_t body_len, const Header& header,
                 RawFrame& out, std::string& err, uint32_t max_payload = kDefaultMaxPayloadBytes);

}  // namespace csp
