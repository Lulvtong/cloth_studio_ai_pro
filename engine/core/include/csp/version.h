#pragma once

#include <cstdint>
#include <string>

namespace csp {

inline constexpr const char* kEngineVersion = "0.9.5";
inline constexpr uint16_t kProtocolMajor = 1;
inline constexpr uint16_t kProtocolMinor = 0;
inline constexpr const char* kProtocolVersionString = "1.0";
inline constexpr uint32_t kDefaultMaxPayloadBytes = 256u * 1024u * 1024u;

inline std::string platform_string() {
#if defined(_WIN32)
    return "windows-x64";
#elif defined(__APPLE__)
    return "macos-x64";
#else
    return "linux-x64";
#endif
}

inline std::string build_git_string() {
#ifdef CSP_BUILD_GIT
    return CSP_BUILD_GIT;
#else
    return "dev";
#endif
}

inline bool cuda_compiled() {
#ifdef CSP_WITH_CUDA
    return true;
#else
    return false;
#endif
}

}  // namespace csp
