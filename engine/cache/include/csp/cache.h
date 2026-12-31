#pragma once

#include <array>
#include <cstdint>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

namespace csp::cache {

inline constexpr char kCacheMagic[8] = {'C', 'S', 'P', 'C', '0', '0', '0', '1'};
inline constexpr uint32_t kCacheVersion = 1;
inline constexpr uint32_t kCacheHeaderSize = 128;
inline constexpr uint32_t kCacheIndexEntrySize = 32;
inline constexpr uint32_t kCacheFlagComplete = 1u << 31;

struct CacheHeader {
    uint32_t header_size = kCacheHeaderSize;
    uint32_t cache_version = kCacheVersion;
    std::string engine_version;
    uint64_t topology_version = 1;
    uint32_t vertex_count = 0;
    uint32_t triangle_count = 0;
    int32_t frame_start = 0;
    uint32_t frame_count = 0;
    uint32_t frame_rate_num = 30;
    uint32_t frame_rate_den = 1;
    uint64_t index_offset = kCacheHeaderSize;
    uint32_t frame_bytes = 0;
    uint32_t flags = 0;
    std::array<uint8_t, 32> params_sha256{};
};

struct FrameIndexEntry {
    int32_t frame_index = 0;
    double sim_time = 0.0;
    uint64_t data_offset = 0;
    uint32_t data_size = 0;
    uint32_t crc32 = 0;
    uint32_t flags = 0;
};

std::array<uint8_t, 32> sha256(const std::string& data);

class CacheWriter {
public:
    CacheWriter() = default;
    ~CacheWriter();

    bool open(const std::filesystem::path& final_path, const CacheHeader& header, bool overwrite,
              std::string& error);
    bool add_frame(int32_t frame_index, double sim_time, const std::vector<float>& positions,
                   std::string& error);
    bool finalize(std::string& error);
    void abort();
    uint32_t frames_written() const { return frames_written_; }
    const std::filesystem::path& final_path() const { return final_path_; }

private:
    bool write_header(const CacheHeader& h);
    std::filesystem::path final_path_;
    std::filesystem::path temp_path_;
    std::fstream file_;
    CacheHeader header_;
    std::vector<FrameIndexEntry> index_;
    uint32_t frames_written_ = 0;
    uint64_t data_cursor_ = 0;
    bool is_open_ = false;
    bool finalized_ = false;
};

class CacheReader {
public:
    CacheReader() = default;

    bool open(const std::filesystem::path& path, std::string& error);
    bool has_frame(int32_t frame_index) const;
    bool read_frame(int32_t frame_index, std::vector<float>& positions, double& sim_time,
                    std::string& error) const;
    const CacheHeader& header() const { return header_; }
    const std::vector<FrameIndexEntry>& index() const { return index_; }

private:
    bool parse_header(const uint8_t* buf, CacheHeader& h, std::string& error) const;
    std::filesystem::path path_;
    CacheHeader header_;
    std::vector<FrameIndexEntry> index_;
    uint64_t file_size_ = 0;
    bool valid_ = false;
};

}  // namespace csp::cache
