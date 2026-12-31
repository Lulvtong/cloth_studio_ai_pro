#include "csp/cache.h"

#include <algorithm>
#include <cstring>
#include <iomanip>
#include <sstream>

#include "csp/protocol.h"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

namespace csp::cache {
namespace {

void put_u32(uint8_t* p, uint32_t v) {
    p[0] = static_cast<uint8_t>(v & 0xFF);
    p[1] = static_cast<uint8_t>((v >> 8) & 0xFF);
    p[2] = static_cast<uint8_t>((v >> 16) & 0xFF);
    p[3] = static_cast<uint8_t>((v >> 24) & 0xFF);
}
void put_i32(uint8_t* p, int32_t v) { put_u32(p, static_cast<uint32_t>(v)); }
void put_u64(uint8_t* p, uint64_t v) {
    for (int i = 0; i < 8; ++i) p[i] = static_cast<uint8_t>((v >> (8 * i)) & 0xFF);
}
void put_f64(uint8_t* p, double v) {
    uint64_t bits = 0;
    std::memcpy(&bits, &v, 8);
    put_u64(p, bits);
}
uint32_t get_u32(const uint8_t* p) {
    return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24);
}
int32_t get_i32(const uint8_t* p) { return static_cast<int32_t>(get_u32(p)); }
uint64_t get_u64(const uint8_t* p) {
    uint64_t v = 0;
    for (int i = 0; i < 8; ++i) v |= static_cast<uint64_t>(p[i]) << (8 * i);
    return v;
}
double get_f64(const uint8_t* p) {
    uint64_t bits = get_u64(p);
    double v = 0.0;
    std::memcpy(&v, &bits, 8);
    return v;
}

// --- SHA-256 (self-contained, public-domain style implementation) ---
inline uint32_t rotr(uint32_t x, uint32_t n) { return (x >> n) | (x << (32 - n)); }

std::array<uint8_t, 32> sha256_bytes(const uint8_t* data, size_t len) {
    static const uint32_t K[64] = {
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
        0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
        0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
        0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
        0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
        0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};
    uint32_t h[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                     0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    std::vector<uint8_t> msg(data, data + len);
    const uint64_t bit_len = static_cast<uint64_t>(len) * 8;
    msg.push_back(0x80);
    while (msg.size() % 64 != 56) msg.push_back(0);
    for (int i = 7; i >= 0; --i) msg.push_back(static_cast<uint8_t>((bit_len >> (8 * i)) & 0xFF));

    for (size_t off = 0; off < msg.size(); off += 64) {
        uint32_t w[64];
        for (int i = 0; i < 16; ++i) {
            const uint8_t* p = msg.data() + off + i * 4;
            w[i] = (static_cast<uint32_t>(p[0]) << 24) | (static_cast<uint32_t>(p[1]) << 16) |
                   (static_cast<uint32_t>(p[2]) << 8) | p[3];
        }
        for (int i = 16; i < 64; ++i) {
            uint32_t s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
            uint32_t s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16] + s0 + w[i - 7] + s1;
        }
        uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], hh = h[7];
        for (int i = 0; i < 64; ++i) {
            uint32_t S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
            uint32_t ch = (e & f) ^ ((~e) & g);
            uint32_t temp1 = hh + S1 + ch + K[i] + w[i];
            uint32_t S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
            uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
            uint32_t temp2 = S0 + maj;
            hh = g; g = f; f = e; e = d + temp1; d = c; c = b; b = a; a = temp1 + temp2;
        }
        h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
    }
    std::array<uint8_t, 32> out{};
    for (int i = 0; i < 8; ++i) {
        out[i * 4 + 0] = static_cast<uint8_t>((h[i] >> 24) & 0xFF);
        out[i * 4 + 1] = static_cast<uint8_t>((h[i] >> 16) & 0xFF);
        out[i * 4 + 2] = static_cast<uint8_t>((h[i] >> 8) & 0xFF);
        out[i * 4 + 3] = static_cast<uint8_t>(h[i] & 0xFF);
    }
    return out;
}

}  // namespace

std::array<uint8_t, 32> sha256(const std::string& data) {
    return sha256_bytes(reinterpret_cast<const uint8_t*>(data.data()), data.size());
}

CacheWriter::~CacheWriter() {
    if (is_open_ && !finalized_) abort();
}

bool CacheWriter::write_header(const CacheHeader& h) {
    uint8_t buf[kCacheHeaderSize] = {0};
    std::memcpy(buf, kCacheMagic, 8);
    put_u32(buf + 8, kCacheHeaderSize);
    put_u32(buf + 12, kCacheVersion);
    std::memset(buf + 16, 0, 32);
    const size_t vlen = std::min<size_t>(h.engine_version.size(), 31);
    std::memcpy(buf + 16, h.engine_version.data(), vlen);
    put_u64(buf + 48, h.topology_version);
    put_u32(buf + 56, h.vertex_count);
    put_u32(buf + 60, h.triangle_count);
    put_i32(buf + 64, h.frame_start);
    put_u32(buf + 68, h.frame_count);
    put_u32(buf + 72, h.frame_rate_num);
    put_u32(buf + 76, h.frame_rate_den);
    put_u64(buf + 80, h.index_offset);
    put_u32(buf + 88, h.frame_bytes);
    put_u32(buf + 92, h.flags);
    std::memcpy(buf + 96, h.params_sha256.data(), 32);
    file_.seekp(0, std::ios::beg);
    file_.write(reinterpret_cast<const char*>(buf), kCacheHeaderSize);
    return static_cast<bool>(file_);
}

bool CacheWriter::open(const std::filesystem::path& final_path, const CacheHeader& header,
                       bool overwrite, std::string& error) {
    if (is_open_) {
        error = "cache writer already open";
        return false;
    }
    if (header.frame_count == 0 || header.vertex_count == 0 || header.frame_bytes == 0 ||
        header.frame_rate_num == 0 || header.frame_rate_den == 0) {
        error = "invalid cache header";
        return false;
    }
    if (header.frame_bytes != header.vertex_count * 3u * 4u) {
        error = "cache frame_bytes does not match vertex_count";
        return false;
    }
    final_path_ = final_path;
    temp_path_ = final_path;
    temp_path_ += ".tmp";
    if (std::filesystem::exists(final_path_)) {
        if (!overwrite) {
            error = "cache file already exists (overwrite=false): " + final_path_.string();
            return false;
        }
    }
    std::error_code ec;
    if (!final_path_.parent_path().empty()) {
        std::filesystem::create_directories(final_path_.parent_path(), ec);
        if (ec) {
            error = "cannot create cache directory: " + ec.message();
            return false;
        }
    }
    std::filesystem::remove(temp_path_, ec);
    header_ = header;
    header_.header_size = kCacheHeaderSize;
    header_.cache_version = kCacheVersion;
    header_.index_offset = kCacheHeaderSize;
    header_.flags = 0;  // completed flag set on finalize
    index_.clear();
    frames_written_ = 0;
    data_cursor_ = kCacheHeaderSize + static_cast<uint64_t>(header_.frame_count) * kCacheIndexEntrySize;
    file_.open(temp_path_, std::ios::binary | std::ios::in | std::ios::out | std::ios::trunc);
    if (!file_.is_open()) {
        error = "cannot open temp cache file for writing: " + temp_path_.string();
        return false;
    }
    is_open_ = true;
    finalized_ = false;
    // Reserve placeholder header + index table.
    std::vector<uint8_t> zeros(static_cast<size_t>(data_cursor_), 0);
    file_.seekp(0, std::ios::beg);
    file_.write(reinterpret_cast<const char*>(zeros.data()), static_cast<std::streamsize>(zeros.size()));
    if (!file_) {
        error = "cannot reserve cache header/index";
        abort();
        return false;
    }
    file_.flush();
    return true;
}

bool CacheWriter::add_frame(int32_t frame_index, double sim_time, const std::vector<float>& positions,
                            std::string& error) {
    if (!is_open_ || finalized_) {
        error = "cache writer is not open";
        return false;
    }
    if (frames_written_ >= header_.frame_count) {
        error = "too many frames written";
        return false;
    }
    const int32_t expected = header_.frame_start + static_cast<int32_t>(frames_written_);
    if (frame_index != expected) {
        error = "frame index out of sequence: expected " + std::to_string(expected) + ", got " +
                std::to_string(frame_index);
        return false;
    }
    if (positions.size() * sizeof(float) != header_.frame_bytes) {
        error = "frame vertex buffer size mismatch";
        return false;
    }
    FrameIndexEntry entry;
    entry.frame_index = frame_index;
    entry.sim_time = sim_time;
    entry.data_offset = data_cursor_;
    entry.data_size = header_.frame_bytes;
    entry.crc32 = crc32(positions.data(), positions.size() * sizeof(float));
    entry.flags = 0;
    file_.seekp(static_cast<std::streamoff>(data_cursor_), std::ios::beg);
    file_.write(reinterpret_cast<const char*>(positions.data()),
                static_cast<std::streamsize>(positions.size() * sizeof(float)));
    if (!file_) {
        error = "failed writing frame data";
        return false;
    }
    index_.push_back(entry);
    data_cursor_ += entry.data_size;
    frames_written_ += 1;
    return true;
}

bool CacheWriter::finalize(std::string& error) {
    if (!is_open_ || finalized_) {
        error = "cache writer is not open";
        return false;
    }
    if (frames_written_ != header_.frame_count) {
        error = "incomplete cache: wrote " + std::to_string(frames_written_) + " of " +
                std::to_string(header_.frame_count) + " frames";
        return false;
    }
    // Write index table.
    file_.seekp(static_cast<std::streamoff>(header_.index_offset), std::ios::beg);
    for (const auto& e : index_) {
        uint8_t buf[kCacheIndexEntrySize] = {0};
        put_i32(buf + 0, e.frame_index);
        put_f64(buf + 4, e.sim_time);
        put_u64(buf + 12, e.data_offset);
        put_u32(buf + 20, e.data_size);
        put_u32(buf + 24, e.crc32);
        put_u32(buf + 28, e.flags);
        file_.write(reinterpret_cast<const char*>(buf), kCacheIndexEntrySize);
    }
    if (!file_) {
        error = "failed writing cache index";
        return false;
    }
    header_.flags = kCacheFlagComplete;
    if (!write_header(header_)) {
        error = "failed writing cache header";
        return false;
    }
    file_.flush();
    file_.close();
    is_open_ = false;

    // Atomic-ish replace: POSIX rename replaces; Windows MoveFileEx replaces existing.
#ifdef _WIN32
    std::wstring wtmp = temp_path_.wstring();
    std::wstring wfinal = final_path_.wstring();
    if (!MoveFileExW(wtmp.c_str(), wfinal.c_str(), MOVEFILE_REPLACE_EXISTING)) {
        error = "failed to move cache into place (Win32 error " + std::to_string(GetLastError()) + ")";
        return false;
    }
#else
    std::error_code ec;
    std::filesystem::rename(temp_path_, final_path_, ec);
    if (ec) {
        error = "failed to rename temp cache: " + ec.message();
        return false;
    }
#endif
    // Completion marker (auxiliary; header complete flag is authoritative).
    {
        std::filesystem::path done_path = final_path_;
        done_path += ".done";
        std::ofstream done(done_path, std::ios::trunc);
        if (done) {
            done << "cache_version=1\nframes=" << header_.frame_count
                 << "\nframe_bytes=" << header_.frame_bytes
                 << "\nvertex_count=" << header_.vertex_count << "\n";
        }
    }
    finalized_ = true;
    return true;
}

void CacheWriter::abort() {
    if (file_.is_open()) {
        file_.flush();
        file_.close();
    }
    is_open_ = false;
    finalized_ = false;
    // Keep temp_path_ for diagnosis; no final file or .done marker is produced.
}

bool CacheReader::parse_header(const uint8_t* buf, CacheHeader& h, std::string& error) const {
    if (std::memcmp(buf, kCacheMagic, 8) != 0) {
        error = "bad cache magic";
        return false;
    }
    h.header_size = get_u32(buf + 8);
    h.cache_version = get_u32(buf + 12);
    if (h.header_size != kCacheHeaderSize || h.cache_version != kCacheVersion) {
        error = "unsupported cache header_size or cache_version";
        return false;
    }
    char ver[33] = {0};
    std::memcpy(ver, buf + 16, 32);
    h.engine_version.assign(ver);
    h.topology_version = get_u64(buf + 48);
    h.vertex_count = get_u32(buf + 56);
    h.triangle_count = get_u32(buf + 60);
    h.frame_start = get_i32(buf + 64);
    h.frame_count = get_u32(buf + 68);
    h.frame_rate_num = get_u32(buf + 72);
    h.frame_rate_den = get_u32(buf + 76);
    h.index_offset = get_u64(buf + 80);
    h.frame_bytes = get_u32(buf + 88);
    h.flags = get_u32(buf + 92);
    std::memcpy(h.params_sha256.data(), buf + 96, 32);
    return true;
}

bool CacheReader::open(const std::filesystem::path& path, std::string& error) {
    valid_ = false;
    path_ = path;
    std::ifstream in(path, std::ios::binary | std::ios::ate);
    if (!in.is_open()) {
        error = "cannot open cache file: " + path.string();
        return false;
    }
    const auto end_pos = in.tellg();
    if (end_pos < static_cast<std::streamoff>(kCacheHeaderSize)) {
        error = "cache file too small";
        return false;
    }
    file_size_ = static_cast<uint64_t>(end_pos);
    in.seekg(0, std::ios::beg);
    uint8_t hbuf[kCacheHeaderSize];
    in.read(reinterpret_cast<char*>(hbuf), kCacheHeaderSize);
    if (!in || !parse_header(hbuf, header_, error)) return false;
    if ((header_.flags & kCacheFlagComplete) == 0) {
        error = "cache is incomplete (missing complete flag; temp or crashed write?)";
        return false;
    }
    if (header_.frame_count == 0 || header_.frame_count > 10000000u || header_.vertex_count == 0 ||
        header_.frame_bytes != header_.vertex_count * 3u * 4u || header_.frame_rate_num == 0 ||
        header_.frame_rate_den == 0) {
        error = "invalid cache header fields";
        return false;
    }
    if (header_.index_offset < kCacheHeaderSize) {
        error = "invalid cache index_offset";
        return false;
    }
    const uint64_t index_bytes = static_cast<uint64_t>(header_.frame_count) * kCacheIndexEntrySize;
    if (header_.index_offset + index_bytes > file_size_) {
        error = "cache index table exceeds file size";
        return false;
    }
    in.seekg(static_cast<std::streamoff>(header_.index_offset), std::ios::beg);
    index_.clear();
    index_.reserve(header_.frame_count);
    for (uint32_t i = 0; i < header_.frame_count; ++i) {
        uint8_t buf[kCacheIndexEntrySize];
        in.read(reinterpret_cast<char*>(buf), kCacheIndexEntrySize);
        if (!in) {
            error = "truncated cache index";
            return false;
        }
        FrameIndexEntry e;
        e.frame_index = get_i32(buf + 0);
        e.sim_time = get_f64(buf + 4);
        e.data_offset = get_u64(buf + 12);
        e.data_size = get_u32(buf + 20);
        e.crc32 = get_u32(buf + 24);
        e.flags = get_u32(buf + 28);
        if (e.frame_index != header_.frame_start + static_cast<int32_t>(i)) {
            error = "non-sequential frame index in cache";
            return false;
        }
        if (e.data_size != header_.frame_bytes || e.data_offset < header_.index_offset + index_bytes ||
            e.data_offset + e.data_size > file_size_) {
            error = "cache frame entry points outside valid data area";
            return false;
        }
        if (!index_.empty() && e.data_offset < index_.back().data_offset + index_.back().data_size) {
            error = "overlapping cache frame data";
            return false;
        }
        index_.push_back(e);
    }
    valid_ = true;
    return true;
}

bool CacheReader::has_frame(int32_t frame_index) const {
    if (!valid_) return false;
    return std::any_of(index_.begin(), index_.end(),
                       [&](const FrameIndexEntry& e) { return e.frame_index == frame_index; });
}

bool CacheReader::read_frame(int32_t frame_index, std::vector<float>& positions, double& sim_time,
                             std::string& error) const {
    if (!valid_) {
        error = "cache not open";
        return false;
    }
    auto it = std::lower_bound(index_.begin(), index_.end(), frame_index,
                               [](const FrameIndexEntry& e, int32_t idx) { return e.frame_index < idx; });
    if (it == index_.end() || it->frame_index != frame_index) {
        error = "E_CACHE_MISSING_FRAME";
        return false;
    }
    std::ifstream in(path_, std::ios::binary);
    if (!in.is_open()) {
        error = "cannot reopen cache file";
        return false;
    }
    in.seekg(static_cast<std::streamoff>(it->data_offset), std::ios::beg);
    std::vector<uint8_t> raw(it->data_size);
    in.read(reinterpret_cast<char*>(raw.data()), static_cast<std::streamsize>(raw.size()));
    if (!in) {
        error = "failed reading cache frame data";
        return false;
    }
    const uint32_t actual_crc = crc32(raw.data(), raw.size());
    if (actual_crc != it->crc32) {
        error = "cache frame CRC32 mismatch";
        return false;
    }
    positions.resize(raw.size() / sizeof(float));
    std::memcpy(positions.data(), raw.data(), raw.size());
    sim_time = it->sim_time;
    return true;
}

}  // namespace csp::cache
