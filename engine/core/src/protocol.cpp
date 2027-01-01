#include "csp/protocol.h"

#include <cstring>

namespace csp {
namespace {

void put_u16(uint8_t* p, uint16_t v) {
    p[0] = static_cast<uint8_t>(v & 0xFF);
    p[1] = static_cast<uint8_t>((v >> 8) & 0xFF);
}
void put_u32(uint8_t* p, uint32_t v) {
    p[0] = static_cast<uint8_t>(v & 0xFF);
    p[1] = static_cast<uint8_t>((v >> 8) & 0xFF);
    p[2] = static_cast<uint8_t>((v >> 16) & 0xFF);
    p[3] = static_cast<uint8_t>((v >> 24) & 0xFF);
}
uint16_t get_u16(const uint8_t* p) {
    return static_cast<uint16_t>(p[0]) | (static_cast<uint16_t>(p[1]) << 8);
}
uint32_t get_u32(const uint8_t* p) {
    return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24);
}

}  // namespace

uint32_t crc32(const void* data, size_t len, uint32_t seed) {
    static uint32_t table[256];
    static bool init = false;
    if (!init) {
        for (uint32_t i = 0; i < 256; ++i) {
            uint32_t c = i;
            for (int k = 0; k < 8; ++k) {
                c = (c & 1) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
            }
            table[i] = c;
        }
        init = true;
    }
    uint32_t c = seed ^ 0xFFFFFFFFu;
    const auto* bytes = static_cast<const uint8_t*>(data);
    for (size_t i = 0; i < len; ++i) {
        c = table[(c ^ bytes[i]) & 0xFF] ^ (c >> 8);
    }
    return c ^ 0xFFFFFFFFu;
}

bool msg_type_from_name(const std::string& name, uint16_t& code) {
    if (name == "HELLO") code = static_cast<uint16_t>(MsgType::HELLO);
    else if (name == "CAPABILITIES") code = static_cast<uint16_t>(MsgType::CAPABILITIES);
    else if (name == "CREATE_SCENE") code = static_cast<uint16_t>(MsgType::CREATE_SCENE);
    else if (name == "SCENE_CREATED") code = static_cast<uint16_t>(MsgType::SCENE_CREATED);
    else if (name == "SET_SIMULATION") code = static_cast<uint16_t>(MsgType::SET_SIMULATION);
    else if (name == "CONFIG_APPLIED") code = static_cast<uint16_t>(MsgType::CONFIG_APPLIED);
    else if (name == "UPDATE_COLLIDERS") code = static_cast<uint16_t>(MsgType::UPDATE_COLLIDERS);
    else if (name == "COLLIDERS_UPDATED") code = static_cast<uint16_t>(MsgType::COLLIDERS_UPDATED);
    else if (name == "UPDATE_COLLIDER_TRANSFORMS") code = static_cast<uint16_t>(MsgType::UPDATE_COLLIDER_TRANSFORMS);
    else if (name == "COLLIDER_TRANSFORMS_UPDATED") code = static_cast<uint16_t>(MsgType::COLLIDER_TRANSFORMS_UPDATED);
    else if (name == "UPDATE_COLLIDER_DEFORM") code = static_cast<uint16_t>(MsgType::UPDATE_COLLIDER_DEFORM);
    else if (name == "COLLIDER_DEFORM_UPDATED") code = static_cast<uint16_t>(MsgType::COLLIDER_DEFORM_UPDATED);
    else if (name == "START") code = static_cast<uint16_t>(MsgType::START);
    else if (name == "PAUSE" || name == "RESUME" || name == "STEP" || name == "STOP" ||
             name == "RESET" || name == "GRAB")
        code = static_cast<uint16_t>(MsgType::CONTROL);
    else if (name == "COMMAND_ACK") code = static_cast<uint16_t>(MsgType::COMMAND_ACK);
    else if (name == "STATE") code = static_cast<uint16_t>(MsgType::STATE);
    else if (name == "PROGRESS") code = static_cast<uint16_t>(MsgType::PROGRESS);
    else if (name == "UPDATE_PIN_TARGETS") code = static_cast<uint16_t>(MsgType::UPDATE_PIN_TARGETS);
    else if (name == "PIN_TARGETS_UPDATED") code = static_cast<uint16_t>(MsgType::PIN_TARGETS_UPDATED);
    else if (name == "FRAME_RESULT") code = static_cast<uint16_t>(MsgType::FRAME_RESULT);
    else if (name == "BAKE") code = static_cast<uint16_t>(MsgType::BAKE);
    else if (name == "BAKE_DONE") code = static_cast<uint16_t>(MsgType::BAKE_DONE);
    else if (name == "BAKE_CANCEL") code = static_cast<uint16_t>(MsgType::BAKE_CANCEL);
    else if (name == "INVERSE_FIT") code = static_cast<uint16_t>(MsgType::INVERSE_FIT);
    else if (name == "WARNING") code = static_cast<uint16_t>(MsgType::WARNING);
    else if (name == "ERROR") code = static_cast<uint16_t>(MsgType::ERROR);
    else if (name == "SHUTDOWN") code = static_cast<uint16_t>(MsgType::SHUTDOWN);
    else return false;
    return true;
}

std::string msg_type_name(uint16_t code) {
    switch (static_cast<MsgType>(code)) {
        case MsgType::HELLO: return "HELLO";
        case MsgType::CAPABILITIES: return "CAPABILITIES";
        case MsgType::CREATE_SCENE: return "CREATE_SCENE";
        case MsgType::SCENE_CREATED: return "SCENE_CREATED";
        case MsgType::SET_SIMULATION: return "SET_SIMULATION";
        case MsgType::CONFIG_APPLIED: return "CONFIG_APPLIED";
        case MsgType::UPDATE_COLLIDERS: return "UPDATE_COLLIDERS";
        case MsgType::COLLIDERS_UPDATED: return "COLLIDERS_UPDATED";
        case MsgType::UPDATE_COLLIDER_TRANSFORMS: return "UPDATE_COLLIDER_TRANSFORMS";
        case MsgType::COLLIDER_TRANSFORMS_UPDATED: return "COLLIDER_TRANSFORMS_UPDATED";
        case MsgType::UPDATE_COLLIDER_DEFORM: return "UPDATE_COLLIDER_DEFORM";
        case MsgType::COLLIDER_DEFORM_UPDATED: return "COLLIDER_DEFORM_UPDATED";
        case MsgType::START: return "START";
        case MsgType::CONTROL: return "CONTROL";
        case MsgType::COMMAND_ACK: return "COMMAND_ACK";
        case MsgType::STATE: return "STATE";
        case MsgType::PROGRESS: return "PROGRESS";
        case MsgType::UPDATE_PIN_TARGETS: return "UPDATE_PIN_TARGETS";
        case MsgType::PIN_TARGETS_UPDATED: return "PIN_TARGETS_UPDATED";
        case MsgType::FRAME_RESULT: return "FRAME_RESULT";
        case MsgType::BAKE: return "BAKE";
        case MsgType::BAKE_DONE: return "BAKE_DONE";
        case MsgType::BAKE_CANCEL: return "BAKE_CANCEL";
        case MsgType::INVERSE_FIT: return "INVERSE_FIT";
        case MsgType::WARNING: return "WARNING";
        case MsgType::ERROR: return "ERROR";
        case MsgType::SHUTDOWN: return "SHUTDOWN";
    }
    return "UNKNOWN";
}

bool is_control_name(const std::string& name) {
    return name == "PAUSE" || name == "RESUME" || name == "STEP" || name == "STOP" ||
           name == "RESET" || name == "GRAB";
}

void write_header_le(const Header& h, uint8_t* out) {
    std::memcpy(out, kFrameMagic, 4);
    put_u16(out + 4, h.protocol_major);
    put_u16(out + 6, h.protocol_minor);
    put_u16(out + 8, h.msg_type);
    put_u16(out + 10, h.flags);
    put_u32(out + 12, h.request_id);
    put_u32(out + 16, h.json_len);
    put_u32(out + 20, h.binary_len);
    put_u32(out + 24, h.sequence);
    put_u32(out + 28, h.crc32);
}

bool read_header_le(const uint8_t* in, size_t len, Header& h, std::string& err) {
    if (len < kHeaderSize) {
        err = "short header";
        return false;
    }
    if (std::memcmp(in, kFrameMagic, 4) != 0) {
        err = "bad magic (expected CSP1)";
        return false;
    }
    h.protocol_major = get_u16(in + 4);
    h.protocol_minor = get_u16(in + 6);
    h.msg_type = get_u16(in + 8);
    h.flags = get_u16(in + 10);
    h.request_id = get_u32(in + 12);
    h.json_len = get_u32(in + 16);
    h.binary_len = get_u32(in + 20);
    h.sequence = get_u32(in + 24);
    h.crc32 = get_u32(in + 28);
    return true;
}

std::vector<uint8_t> encode_frame(const Header& header_in, const std::string& json,
                                  const std::vector<uint8_t>& binary) {
    Header h = header_in;
    h.protocol_major = kProtocolMajor;
    h.protocol_minor = kProtocolMinor;
    h.json_len = static_cast<uint32_t>(json.size());
    h.binary_len = static_cast<uint32_t>(binary.size());
    std::vector<uint8_t> body;
    body.reserve(json.size() + binary.size());
    body.insert(body.end(), json.begin(), json.end());
    body.insert(body.end(), binary.begin(), binary.end());
    h.crc32 = crc32(body.data(), body.size());
    std::vector<uint8_t> out(kHeaderSize + body.size());
    write_header_le(h, out.data());
    if (!body.empty()) std::memcpy(out.data() + kHeaderSize, body.data(), body.size());
    return out;
}

bool decode_body(const uint8_t* body, size_t body_len, const Header& header, RawFrame& out,
                 std::string& err, uint32_t max_payload) {
    if (static_cast<uint64_t>(header.json_len) + header.binary_len > max_payload) {
        err = "payload exceeds configured limit";
        return false;
    }
    const uint64_t expect = static_cast<uint64_t>(header.json_len) + header.binary_len;
    if (body_len != expect) {
        err = "body length mismatch";
        return false;
    }
    if (header.crc32 != 0) {
        uint32_t actual = crc32(body, body_len);
        if (actual != header.crc32) {
            err = "crc32 mismatch";
            return false;
        }
    }
    out.header = header;
    out.json_bytes.assign(body, body + header.json_len);
    out.binary.assign(body + header.json_len, body + body_len);
    return true;
}

}  // namespace csp
