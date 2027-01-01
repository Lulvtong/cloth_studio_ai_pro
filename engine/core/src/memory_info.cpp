#include "csp/memory_info.h"

#include <cstring>
#include <fstream>
#include <sstream>
#include <string>

#ifdef _WIN32
#include <windows.h>
#include <psapi.h>
#endif

namespace csp {
namespace {

constexpr double kMiBBytes = 1024.0 * 1024.0;

#ifdef _WIN32
using GetProcessMemoryInfoFn = BOOL(WINAPI*)(HANDLE, PROCESS_MEMORY_COUNTERS*, DWORD);

GetProcessMemoryInfoFn resolve_get_process_memory_info() {
    // Resolve dynamically from Kernel32 (exported since Windows 7) so the
    // executable does not need an extra psapi.dll import entry. Fall back to
    // loading psapi.dll on older systems.
    FARPROC proc = GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "GetProcessMemoryInfo");
    if (!proc) {
        HMODULE psapi = LoadLibraryW(L"psapi.dll");
        if (psapi) proc = GetProcAddress(psapi, "GetProcessMemoryInfo");
    }
    GetProcessMemoryInfoFn fn = nullptr;
    static_assert(sizeof(fn) == sizeof(proc), "unexpected function pointer size");
    std::memcpy(&fn, &proc, sizeof(fn));
    return fn;
}
#endif

}  // namespace

ProcessMemoryInfo sample_process_memory() {
    ProcessMemoryInfo info;
#ifdef _WIN32
    auto fn = resolve_get_process_memory_info();
    if (!fn) return info;
    PROCESS_MEMORY_COUNTERS pmc{};
    if (!fn(GetCurrentProcess(), &pmc, static_cast<DWORD>(sizeof(pmc)))) return info;
    info.has_rss = true;
    info.rss_mb = static_cast<double>(pmc.WorkingSetSize) / kMiBBytes;
    info.has_peak = true;
    info.peak_mb = static_cast<double>(pmc.PeakWorkingSetSize) / kMiBBytes;
#else
    std::ifstream status("/proc/self/status");
    if (!status.is_open()) return info;
    std::string line;
    unsigned long long rss_kb = 0;
    unsigned long long hwm_kb = 0;
    while (std::getline(status, line)) {
        if (line.rfind("VmRSS:", 0) == 0) {
            std::istringstream iss(line.substr(6));
            iss >> rss_kb;
        } else if (line.rfind("VmHWM:", 0) == 0) {
            std::istringstream iss(line.substr(6));
            iss >> hwm_kb;
        }
    }
    if (rss_kb > 0) {
        info.has_rss = true;
        info.rss_mb = static_cast<double>(rss_kb) / 1024.0;
    }
    if (hwm_kb > 0) {
        info.has_peak = true;
        info.peak_mb = static_cast<double>(hwm_kb) / 1024.0;
    }
#endif
    return info;
}

}  // namespace csp
