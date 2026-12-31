#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace csp::gpu {

struct GpuDevice {
    int index = 0;
    std::string name;
    std::string backend = "cuda";
    std::string compute_capability;
    uint64_t vram_total_mb = 0;
    uint64_t vram_free_mb = 0;
    std::string driver_version;
    std::string cuda_runtime;
};

struct GpuProbeResult {
    bool cuda_compiled = false;
    bool available = false;
    std::string error;
    std::vector<GpuDevice> devices;
};

struct CudaSelfTestResult {
    bool ok = false;
    bool cuda_compiled = false;
    float max_abs_error = 0.0f;
    std::string detail;
    std::string error;
};

GpuProbeResult probe_gpu();
CudaSelfTestResult cuda_self_test();

}  // namespace csp::gpu
