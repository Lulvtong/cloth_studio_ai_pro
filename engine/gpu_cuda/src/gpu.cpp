#include "csp/gpu.h"

#include "csp/opencl_accel.h"
#include "csp/version.h"

#ifdef CSP_WITH_CUDA
namespace csp::gpu {
GpuProbeResult probe_gpu_cuda();
CudaSelfTestResult cuda_self_test_cuda();
}  // namespace csp::gpu
#endif

namespace csp::gpu {

GpuProbeResult probe_gpu() {
    GpuProbeResult r;
    r.cuda_compiled = cuda_compiled();
    std::string cuda_error;
#ifdef CSP_WITH_CUDA
    r = probe_gpu_cuda();
    cuda_error = r.error;
#else
    cuda_error = "CUDA backend not compiled (build with -DCSP_WITH_CUDA=ON on a machine with CUDA Toolkit)";
#endif
    // Cross-vendor OpenCL devices: works on AMD/Intel/NVIDIA GPUs without CUDA SDK.
    std::vector<OpenCLDeviceInfo> ocl;
    std::string ocl_error;
    if (list_opencl_devices(ocl, ocl_error)) {
        for (const auto& d : ocl) {
            GpuDevice g;
            g.index = static_cast<int>(r.devices.size());
            g.name = d.name;
            g.backend = "opencl";
            g.compute_capability = d.version + " | " + d.platform;
            g.vram_total_mb = d.global_mem_bytes / (1024ull * 1024ull);
            g.vram_free_mb = g.vram_total_mb;
            g.driver_version = d.driver_version;
            g.cuda_runtime = "opencl:" + std::to_string(d.compute_units) + "CU";
            r.devices.push_back(g);
        }
        r.available = !r.devices.empty();
        r.error.clear();
    } else if (!r.available) {
        r.available = false;
        r.error = cuda_error;
        if (!r.error.empty() && !ocl_error.empty()) r.error += "; ";
        r.error += ocl_error;
    }
    return r;
}

CudaSelfTestResult cuda_self_test() {
#ifdef CSP_WITH_CUDA
    return cuda_self_test_cuda();
#else
    CudaSelfTestResult r;
    r.ok = false;
    r.cuda_compiled = false;
    r.error = "CUDA backend not compiled (build with -DCSP_WITH_CUDA=ON on a machine with CUDA Toolkit)";
    return r;
#endif
}

}  // namespace csp::gpu
