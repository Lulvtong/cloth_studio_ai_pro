// Optional CUDA probe and minimal verification kernel for stage 1 B2.
// This file is only compiled when CSP_WITH_CUDA=ON.
#include <cuda_runtime.h>
#include <cmath>
#include <cstdio>
#include <sstream>
#include <string>

#include "csp/gpu.h"

namespace csp::gpu {
namespace {

std::string cuda_version_string(int v) {
    if (v <= 0) return "unknown";
    std::ostringstream oss;
    oss << (v / 1000) << "." << ((v % 1000) / 10);
    return oss.str();
}

__global__ void vec_add_kernel(const float* a, const float* b, float* out, int n) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i < n) out[i] = a[i] + b[i];
}

}  // namespace

GpuProbeResult probe_gpu_cuda() {
    GpuProbeResult r;
    r.cuda_compiled = true;
    int runtime_ver = 0;
    int driver_ver = 0;
    cudaError_t err = cudaRuntimeGetVersion(&runtime_ver);
    if (err != cudaSuccess) {
        r.error = std::string("cudaRuntimeGetVersion failed: ") + cudaGetErrorString(err);
        return r;
    }
    err = cudaDriverGetVersion(&driver_ver);
    if (err != cudaSuccess) {
        r.error = std::string("cudaDriverGetVersion failed: ") + cudaGetErrorString(err);
        return r;
    }
    int count = 0;
    err = cudaGetDeviceCount(&count);
    if (err != cudaSuccess) {
        r.error = std::string("cudaGetDeviceCount failed: ") + cudaGetErrorString(err);
        return r;
    }
    if (count <= 0) {
        r.error = "NO_CUDA_DEVICE: no CUDA-capable device detected";
        return r;
    }
    for (int i = 0; i < count; ++i) {
        cudaDeviceProp prop{};
        err = cudaGetDeviceProperties(&prop, i);
        if (err != cudaSuccess) {
            r.error = std::string("cudaGetDeviceProperties failed: ") + cudaGetErrorString(err);
            return r;
        }
        size_t free_bytes = 0, total_bytes = 0;
        cudaSetDevice(i);
        cudaError_t mem_err = cudaMemGetInfo(&free_bytes, &total_bytes);
        if (mem_err != cudaSuccess) {
            free_bytes = 0;
            total_bytes = 0;
        }
        GpuDevice d;
        d.index = i;
        d.name = prop.name;
        d.compute_capability = std::to_string(prop.major) + "." + std::to_string(prop.minor);
        d.vram_total_mb = static_cast<uint64_t>(total_bytes) / (1024ull * 1024ull);
        d.vram_free_mb = static_cast<uint64_t>(free_bytes) / (1024ull * 1024ull);
        d.driver_version = cuda_version_string(driver_ver);
        d.cuda_runtime = cuda_version_string(runtime_ver);
        r.devices.push_back(d);
    }
    r.available = true;
    return r;
}

CudaSelfTestResult cuda_self_test_cuda() {
    CudaSelfTestResult out;
    out.cuda_compiled = true;
    GpuProbeResult probe = probe_gpu_cuda();
    if (!probe.available) {
        out.error = probe.error.empty() ? "CUDA unavailable" : probe.error;
        return out;
    }
    constexpr int n = 1024;
    float ha[n], hb[n], hout[n];
    for (int i = 0; i < n; ++i) {
        ha[i] = static_cast<float>(i) * 0.5f;
        hb[i] = 1.25f;
        hout[i] = -999.0f;
    }
    float *da = nullptr, *db = nullptr, *dc = nullptr;
    cudaError_t err = cudaSetDevice(probe.devices[0].index);
    if (err == cudaSuccess) err = cudaMalloc(&da, sizeof(ha));
    if (err == cudaSuccess) err = cudaMalloc(&db, sizeof(hb));
    if (err == cudaSuccess) err = cudaMalloc(&dc, sizeof(hout));
    if (err == cudaSuccess) err = cudaMemcpy(da, ha, sizeof(ha), cudaMemcpyHostToDevice);
    if (err == cudaSuccess) err = cudaMemcpy(db, hb, sizeof(hb), cudaMemcpyHostToDevice);
    if (err == cudaSuccess) {
        vec_add_kernel<<<(n + 255) / 256, 256>>>(da, db, dc, n);
        err = cudaGetLastError();
    }
    if (err == cudaSuccess) err = cudaDeviceSynchronize();
    if (err == cudaSuccess) err = cudaMemcpy(hout, dc, sizeof(hout), cudaMemcpyDeviceToHost);
    if (err != cudaSuccess) {
        out.error = std::string("CUDA self-test failed: ") + cudaGetErrorString(err);
        if (da) cudaFree(da);
        if (db) cudaFree(db);
        if (dc) cudaFree(dc);
        return out;
    }
    cudaFree(da);
    cudaFree(db);
    cudaFree(dc);
    float max_err = 0.0f;
    for (int i = 0; i < n; ++i) {
        float expect = ha[i] + hb[i];
        float e = std::fabs(hout[i] - expect);
        if (e > max_err) max_err = e;
    }
    out.max_abs_error = max_err;
    out.ok = max_err < 1e-5f;
    out.detail = "vec_add_kernel n=1024 max_abs_err=" + std::to_string(max_err);
    if (!out.ok) out.error = "kernel result verification failed (max_abs_err >= 1e-5)";
    return out;
}

}  // namespace csp::gpu
