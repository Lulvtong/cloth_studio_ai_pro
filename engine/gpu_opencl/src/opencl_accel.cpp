#include "csp/opencl_accel.h"

#include <algorithm>
#include <cctype>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#ifdef _WIN32
#include <windows.h>
#else
#include <dlfcn.h>
#endif

namespace csp {
namespace {

// Minimal OpenCL 1.2 API typedefs (loaded dynamically so no SDK is needed at
// build time; works with any vendor ICD: NVIDIA, AMD, Intel).
using cl_int = int;
using cl_uint = unsigned int;
using cl_ulong = unsigned long long;
using cl_bitfield = cl_ulong;
using cl_device_type = cl_bitfield;
using cl_mem_flags = cl_bitfield;
using cl_command_queue_properties = cl_bitfield;
using cl_platform_id = void*;
using cl_device_id = void*;
using cl_context = void*;
using cl_command_queue = void*;
using cl_mem = void*;
using cl_program = void*;
using cl_kernel = void*;
using cl_context_properties = intptr_t;

constexpr cl_int CL_SUCCESS = 0;
constexpr cl_device_type CL_DEVICE_TYPE_GPU = 1u << 2;
constexpr cl_uint CL_PLATFORM_NAME = 0x0902;
constexpr cl_uint CL_DEVICE_NAME = 0x102B;
constexpr cl_uint CL_DEVICE_VENDOR = 0x102C;
constexpr cl_uint CL_DRIVER_VERSION = 0x102D;
constexpr cl_uint CL_DEVICE_VERSION = 0x102F;
constexpr cl_uint CL_DEVICE_GLOBAL_MEM_SIZE = 0x101F;
constexpr cl_uint CL_DEVICE_MAX_COMPUTE_UNITS = 0x1002;
constexpr cl_uint CL_PROGRAM_BUILD_LOG = 0x1183;
constexpr cl_context_properties CL_CONTEXT_PLATFORM = 0x1084;
constexpr cl_mem_flags CL_MEM_READ_WRITE = 1u << 0;
constexpr cl_mem_flags CL_MEM_COPY_HOST_PTR = 1u << 5;
constexpr cl_ulong CL_TRUE = 1;

struct float4_t { float x, y, z, w; };

struct ClApi {
    void* lib = nullptr;
    cl_int (*GetPlatformIDs)(cl_uint, cl_platform_id*, cl_uint*) = nullptr;
    cl_int (*GetPlatformInfo)(cl_platform_id, cl_uint, size_t, void*, size_t*) = nullptr;
    cl_int (*GetDeviceIDs)(cl_platform_id, cl_device_type, cl_uint, cl_device_id*, cl_uint*) = nullptr;
    cl_int (*GetDeviceInfo)(cl_device_id, cl_uint, size_t, void*, size_t*) = nullptr;
    cl_context (*CreateContext)(const cl_context_properties*, cl_uint, const cl_device_id*, void*,
                                void*, cl_int*) = nullptr;
    cl_command_queue (*CreateCommandQueue)(cl_context, cl_device_id, cl_command_queue_properties,
                                           cl_int*) = nullptr;
    cl_program (*CreateProgramWithSource)(cl_context, cl_uint, const char**, const size_t*,
                                          cl_int*) = nullptr;
    cl_int (*BuildProgram)(cl_program, cl_uint, const cl_device_id*, const char*, void*, void*) = nullptr;
    cl_int (*GetProgramBuildInfo)(cl_program, cl_device_id, cl_uint, size_t, void*, size_t*) = nullptr;
    cl_kernel (*CreateKernel)(cl_program, const char*, cl_int*) = nullptr;
    cl_int (*SetKernelArg)(cl_kernel, cl_uint, size_t, const void*) = nullptr;
    cl_mem (*CreateBuffer)(cl_context, cl_mem_flags, size_t, void*, cl_int*) = nullptr;
    cl_int (*EnqueueWriteBuffer)(cl_command_queue, cl_mem, cl_uint, size_t, size_t, const void*,
                                 cl_uint, const void*, void*) = nullptr;
    cl_int (*EnqueueReadBuffer)(cl_command_queue, cl_mem, cl_uint, size_t, size_t, void*, cl_uint,
                                const void*, void*) = nullptr;
    cl_int (*EnqueueNDRangeKernel)(cl_command_queue, cl_kernel, cl_uint, const size_t*,
                                   const size_t*, const size_t*, cl_uint, const void*, void*) = nullptr;
    cl_int (*Finish)(cl_command_queue) = nullptr;
    cl_int (*EnqueueFillBuffer)(cl_command_queue, cl_mem, const void*, size_t, size_t, size_t,
                                 cl_uint, const void*, void*) = nullptr;
    cl_int (*ReleaseMemObject)(cl_mem) = nullptr;
    cl_int (*ReleaseKernel)(cl_kernel) = nullptr;
    cl_int (*ReleaseProgram)(cl_program) = nullptr;
    cl_int (*ReleaseCommandQueue)(cl_command_queue) = nullptr;
    cl_int (*ReleaseContext)(cl_context) = nullptr;
};

template <typename T>
bool load_sym(void* lib, const char* name, T& fn) {
#ifdef _WIN32
    fn = reinterpret_cast<T>(GetProcAddress(static_cast<HMODULE>(lib), name));
#else
    fn = reinterpret_cast<T>(dlsym(lib, name));
#endif
    return fn != nullptr;
}

bool load_api(ClApi& api, std::string& error) {
    if (api.lib) return true;
#ifdef _WIN32
    HMODULE lib = LoadLibraryA("OpenCL.dll");
#else
    void* lib = dlopen("libOpenCL.so.1", RTLD_NOW | RTLD_LOCAL);
    if (!lib) lib = dlopen("libOpenCL.so", RTLD_NOW | RTLD_LOCAL);
#endif
    if (!lib) {
        error = "OpenCL runtime not found (OpenCL.dll / libOpenCL.so missing)";
        return false;
    }
    api.lib = lib;
    bool ok = load_sym(lib, "clGetPlatformIDs", api.GetPlatformIDs) &&
              load_sym(lib, "clGetPlatformInfo", api.GetPlatformInfo) &&
              load_sym(lib, "clGetDeviceIDs", api.GetDeviceIDs) &&
              load_sym(lib, "clGetDeviceInfo", api.GetDeviceInfo) &&
              load_sym(lib, "clCreateContext", api.CreateContext) &&
              load_sym(lib, "clCreateCommandQueue", api.CreateCommandQueue) &&
              load_sym(lib, "clCreateProgramWithSource", api.CreateProgramWithSource) &&
              load_sym(lib, "clBuildProgram", api.BuildProgram) &&
              load_sym(lib, "clGetProgramBuildInfo", api.GetProgramBuildInfo) &&
              load_sym(lib, "clCreateKernel", api.CreateKernel) &&
              load_sym(lib, "clSetKernelArg", api.SetKernelArg) &&
              load_sym(lib, "clCreateBuffer", api.CreateBuffer) &&
              load_sym(lib, "clEnqueueWriteBuffer", api.EnqueueWriteBuffer) &&
              load_sym(lib, "clEnqueueReadBuffer", api.EnqueueReadBuffer) &&
              load_sym(lib, "clEnqueueNDRangeKernel", api.EnqueueNDRangeKernel) &&
              load_sym(lib, "clFinish", api.Finish) &&
              load_sym(lib, "clReleaseMemObject", api.ReleaseMemObject) &&
              load_sym(lib, "clReleaseKernel", api.ReleaseKernel) &&
              load_sym(lib, "clReleaseProgram", api.ReleaseProgram) &&
              load_sym(lib, "clReleaseCommandQueue", api.ReleaseCommandQueue) &&
              load_sym(lib, "clReleaseContext", api.ReleaseContext);
    // Optional OpenCL 1.2 entry point: avoids uploading a host zero buffer every substep.
    load_sym(lib, "clEnqueueFillBuffer", api.EnqueueFillBuffer);
    if (!ok) {
        error = "OpenCL runtime is missing required 1.2 entry points";
        api = ClApi{};
        return false;
    }
    return true;
}

std::string get_info_string(const ClApi& api, cl_device_id dev, cl_uint key) {
    size_t sz = 0;
    if (api.GetDeviceInfo(dev, key, 0, nullptr, &sz) != CL_SUCCESS || sz == 0) return {};
    std::string s(sz, '\0');
    if (api.GetDeviceInfo(dev, key, s.size(), s.data(), nullptr) != CL_SUCCESS) return {};
    while (!s.empty() && s.back() == '\0') s.pop_back();
    return s;
}

std::string get_platform_info_string(const ClApi& api, cl_platform_id p, cl_uint key) {
    size_t sz = 0;
    if (api.GetPlatformInfo(p, key, 0, nullptr, &sz) != CL_SUCCESS || sz == 0) return {};
    std::string s(sz, '\0');
    if (api.GetPlatformInfo(p, key, s.size(), s.data(), nullptr) != CL_SUCCESS) return {};
    while (!s.empty() && s.back() == '\0') s.pop_back();
    return s;
}

struct DeviceEntry {
    OpenCLDeviceInfo info;
    cl_platform_id platform = nullptr;
    cl_device_id device = nullptr;
};

bool is_discrete_name(const std::string& n) {
    std::string l = n;
    std::transform(l.begin(), l.end(), l.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    for (const char* k : {"nvidia", "geforce", "quadro", "rtx", "gtx", "radeon", "amd"}) {
        if (l.find(k) != std::string::npos) return true;
    }
    return false;
}

bool enumerate_devices(const ClApi& api, std::vector<DeviceEntry>& out, std::string& error) {
    out.clear();
    cl_uint np = 0;
    cl_int rc = api.GetPlatformIDs(0, nullptr, &np);
    if (rc != CL_SUCCESS || np == 0) {
        error = "no OpenCL platform found (OpenCL runtime not installed or no driver ICD)";
        return false;
    }
    std::vector<cl_platform_id> platforms(np, nullptr);
    api.GetPlatformIDs(np, platforms.data(), nullptr);
    for (cl_platform_id p : platforms) {
        cl_uint nd = 0;
        if (api.GetDeviceIDs(p, CL_DEVICE_TYPE_GPU, 0, nullptr, &nd) != CL_SUCCESS || nd == 0) continue;
        std::vector<cl_device_id> devs(nd, nullptr);
        if (api.GetDeviceIDs(p, CL_DEVICE_TYPE_GPU, nd, devs.data(), nullptr) != CL_SUCCESS) continue;
        for (cl_device_id d : devs) {
            DeviceEntry e;
            e.platform = p;
            e.device = d;
            e.info.name = get_info_string(api, d, CL_DEVICE_NAME);
            e.info.vendor = get_info_string(api, d, CL_DEVICE_VENDOR);
            e.info.version = get_info_string(api, d, CL_DEVICE_VERSION);
            e.info.driver_version = get_info_string(api, d, CL_DRIVER_VERSION);
            e.info.platform = get_platform_info_string(api, p, CL_PLATFORM_NAME);
            cl_ulong mem = 0;
            if (api.GetDeviceInfo(d, CL_DEVICE_GLOBAL_MEM_SIZE, sizeof(mem), &mem, nullptr) == CL_SUCCESS) {
                e.info.global_mem_bytes = static_cast<uint64_t>(mem);
            }
            cl_uint cu = 0;
            if (api.GetDeviceInfo(d, CL_DEVICE_MAX_COMPUTE_UNITS, sizeof(cu), &cu, nullptr) == CL_SUCCESS) {
                e.info.compute_units = static_cast<uint32_t>(cu);
            }
            out.push_back(e);
        }
    }
    if (out.empty()) {
        error = "OpenCL runtime present but no OpenCL GPU device was found";
        return false;
    }
    std::stable_sort(out.begin(), out.end(), [](const DeviceEntry& a, const DeviceEntry& b) {
        return static_cast<int>(is_discrete_name(a.info.name)) > static_cast<int>(is_discrete_name(b.info.name));
    });
    for (size_t i = 0; i < out.size(); ++i) out[i].info.index = static_cast<int>(i);
    return true;
}

const char* kKernelSource = R"CLC(
__kernel void k_predict(__global float4* pos, __global float4* prev, __global float4* vel,
                        const __global float4* pin_targets, const __global float4* grab_offsets,
                        const __global uchar* flags, const float h, const float damp,
                        const float4 gravity, const float4 grab_target, const float4 grab_vel,
                        const float4 grab_from, const float grab_alpha,
                        const uint grab_active, const uint n) {
    uint i = get_global_id(0);
    if (i >= n) return;
    uchar f = flags[i];
    if (f & 1) {
        float4 p = pin_targets[i];
        p.w = 0.0f;
        pos[i] = p;
        prev[i] = p;
        vel[i] = (float4)(0.0f, 0.0f, 0.0f, 0.0f);
        return;
    }
    if ((f & 2) && grab_active) {
        float4 base = grab_from + (grab_target - grab_from) * grab_alpha;
        float4 p = base + grab_offsets[i];
        p.w = 0.0f;
        prev[i] = pos[i];
        pos[i] = p;
        vel[i] = grab_vel;
        return;
    }
    float4 v = vel[i];
    v.x += gravity.x * h;
    v.y += gravity.y * h;
    v.z += gravity.z * h;
    v.w = 0.0f;
    v.x *= damp;
    v.y *= damp;
    v.z *= damp;
    prev[i] = pos[i];
    float4 p = pos[i];
    p.x += v.x * h;
    p.y += v.y * h;
    p.z += v.z * h;
    p.w = 0.0f;
    pos[i] = p;
    vel[i] = v;
}

__kernel void k_distance(__global float4* pos, __global float* lambda,
                         const __global uint* ca, const __global uint* cb,
                         const __global float* crest, const __global float* ccomp,
                         const __global float* invm, const __global uint* indices,
                         const uint offset, const uint count, const uint lambda_base,
                         const float h) {
    uint gid = get_global_id(0);
    if (gid >= count) return;
    uint ci = indices[offset + gid];
    uint a = ca[ci];
    uint b = cb[ci];
    float4 pa = pos[a];
    float4 pb = pos[b];
    float dx = pb.x - pa.x;
    float dy = pb.y - pa.y;
    float dz = pb.z - pa.z;
    float len = sqrt(dx * dx + dy * dy + dz * dz);
    if (len < 1e-7f) return;
    float wa = invm[a];
    float wb = invm[b];
    float wsum = wa + wb;
    if (wsum <= 0.0f) return;
    float nx = dx / len;
    float ny = dy / len;
    float nz = dz / len;
    float C = len - crest[ci];
    float alpha = ccomp[ci] / (h * h);
    uint li = lambda_base + ci;
    float lam = lambda[li];
    float dl = (-C - alpha * lam) / (wsum + alpha);
    lambda[li] = lam + dl;
    if (wa > 0.0f) {
        pa.x -= nx * dl * wa;
        pa.y -= ny * dl * wa;
        pa.z -= nz * dl * wa;
        pa.w = 0.0f;
        pos[a] = pa;
    }
    if (wb > 0.0f) {
        pb.x += nx * dl * wb;
        pb.y += ny * dl * wb;
        pb.z += nz * dl * wb;
        pb.w = 0.0f;
        pos[b] = pb;
    }
}
)CLC";

void pack4(const std::vector<float>& src3, std::vector<float>& dst4) {
    const size_t n = src3.size() / 3;
    dst4.assign(n * 4, 0.0f);
    for (size_t i = 0; i < n; ++i) {
        dst4[i * 4 + 0] = src3[i * 3 + 0];
        dst4[i * 4 + 1] = src3[i * 3 + 1];
        dst4[i * 4 + 2] = src3[i * 3 + 2];
    }
}

void unpack4(const std::vector<float>& src4, std::vector<float>& dst3) {
    const size_t n = src4.size() / 4;
    dst3.resize(n * 3);
    for (size_t i = 0; i < n; ++i) {
        dst3[i * 3 + 0] = src4[i * 4 + 0];
        dst3[i * 3 + 1] = src4[i * 4 + 1];
        dst3[i * 3 + 2] = src4[i * 4 + 2];
    }
}

struct ColorGroup {
    uint32_t offset = 0;
    uint32_t count = 0;
};

struct PackedConstraints {
    std::vector<uint32_t> a, b;
    std::vector<float> rest, compliance;
    std::vector<uint32_t> indices;
    std::vector<ColorGroup> groups;
};

PackedConstraints pack_colored(const std::vector<GpuEdgeConstraint>& cs, uint32_t n) {
    PackedConstraints out;
    const size_t m = cs.size();
    out.a.resize(m);
    out.b.resize(m);
    out.rest.resize(m);
    out.compliance.resize(m);
    for (size_t i = 0; i < m; ++i) {
        out.a[i] = cs[i].a;
        out.b[i] = cs[i].b;
        out.rest[i] = cs[i].rest;
        out.compliance[i] = cs[i].compliance;
    }
    std::vector<std::vector<uint32_t>> colors;
    std::vector<std::vector<uint32_t>> marks;  // marks[color][vertex] = stamp
    for (uint32_t i = 0; i < m; ++i) {
        const uint32_t a = cs[i].a, b = cs[i].b;
        bool placed = false;
        for (size_t c = 0; c < colors.size(); ++c) {
            if (marks[c][a] == 0u && marks[c][b] == 0u) {
                marks[c][a] = 1u;
                marks[c][b] = 1u;
                colors[c].push_back(i);
                placed = true;
                break;
            }
        }
        if (!placed) {
            colors.emplace_back();
            marks.emplace_back(n, 0u);
            marks.back()[a] = 1u;
            marks.back()[b] = 1u;
            colors.back().push_back(i);
        }
    }
    out.indices.reserve(m);
    for (const auto& col : colors) {
        ColorGroup g;
        g.offset = static_cast<uint32_t>(out.indices.size());
        g.count = static_cast<uint32_t>(col.size());
        out.indices.insert(out.indices.end(), col.begin(), col.end());
        out.groups.push_back(g);
    }
    return out;
}

}  // namespace

bool list_opencl_devices(std::vector<OpenCLDeviceInfo>& out, std::string& error) {
    out.clear();
    ClApi api;
    if (!load_api(api, error)) return false;
    std::vector<DeviceEntry> entries;
    if (!enumerate_devices(api, entries, error)) return false;
    for (const auto& e : entries) out.push_back(e.info);
    return true;
}

struct OpenCLAccel::Impl {
    ClApi api;
    cl_context ctx = nullptr;
    cl_command_queue queue = nullptr;
    cl_program program = nullptr;
    cl_kernel k_predict = nullptr;
    cl_kernel k_distance = nullptr;
    cl_mem pos = nullptr, prev = nullptr, vel = nullptr;
    cl_mem pin_targets = nullptr, grab_offsets = nullptr, flags = nullptr, invm = nullptr;
    cl_mem lambda = nullptr;
    cl_mem s_a = nullptr, s_b = nullptr, s_rest = nullptr, s_comp = nullptr, s_idx = nullptr;
    cl_mem b_a = nullptr, b_b = nullptr, b_rest = nullptr, b_comp = nullptr, b_idx = nullptr;
    uint32_t n = 0;
    PackedConstraints stretch;
    PackedConstraints bend;
    std::vector<float> zeros;
    std::vector<float> tmp4_a, tmp4_b, tmp4_c;
    float grab_target[3] = {0.0f, 0.0f, 0.0f};
    float grab_vel[3] = {0.0f, 0.0f, 0.0f};

    std::string err_text(const char* what, cl_int rc) const {
        return std::string(what) + " failed (OpenCL error " + std::to_string(rc) + ")";
    }

    cl_mem make_buf(size_t bytes, const void* host, cl_int& rc) {
        const size_t sz = std::max<size_t>(bytes, 16);
        const cl_mem_flags fl = CL_MEM_READ_WRITE | (host ? CL_MEM_COPY_HOST_PTR : 0);
        return api.CreateBuffer(ctx, fl, sz, const_cast<void*>(host), &rc);
    }
};

OpenCLAccel::OpenCLAccel() = default;

OpenCLAccel::~OpenCLAccel() { shutdown(); }

void OpenCLAccel::shutdown() {
    ready_ = false;
    if (!impl_) return;
    auto& a = impl_->api;
    auto rel_mem = [&](cl_mem& m) { if (m) { a.ReleaseMemObject(m); m = nullptr; } };
    rel_mem(impl_->s_a); rel_mem(impl_->s_b); rel_mem(impl_->s_rest); rel_mem(impl_->s_comp); rel_mem(impl_->s_idx);
    rel_mem(impl_->b_a); rel_mem(impl_->b_b); rel_mem(impl_->b_rest); rel_mem(impl_->b_comp); rel_mem(impl_->b_idx);
    rel_mem(impl_->pos); rel_mem(impl_->prev); rel_mem(impl_->vel);
    rel_mem(impl_->pin_targets); rel_mem(impl_->grab_offsets); rel_mem(impl_->flags); rel_mem(impl_->invm);
    rel_mem(impl_->lambda);
    if (impl_->k_predict) a.ReleaseKernel(impl_->k_predict);
    if (impl_->k_distance) a.ReleaseKernel(impl_->k_distance);
    if (impl_->program) a.ReleaseProgram(impl_->program);
    if (impl_->queue) a.ReleaseCommandQueue(impl_->queue);
    if (impl_->ctx) a.ReleaseContext(impl_->ctx);
    delete impl_;
    impl_ = nullptr;
}

bool OpenCLAccel::init(uint32_t vertex_count, const std::vector<GpuEdgeConstraint>& stretch,
                       const std::vector<GpuEdgeConstraint>& bend, std::string& error,
                       int device_index) {
    shutdown();
    if (vertex_count == 0) {
        error = "OpenCL: zero vertices";
        return false;
    }
    auto* im = new Impl();
    impl_ = im;
    if (!load_api(im->api, error)) { shutdown(); return false; }
    std::vector<DeviceEntry> entries;
    if (!enumerate_devices(im->api, entries, error)) { shutdown(); return false; }
    if (device_index >= 0 && static_cast<size_t>(device_index) >= entries.size()) {
        error = "OpenCL device index out of range";
        shutdown();
        return false;
    }
    const DeviceEntry& dev = entries[device_index >= 0 ? device_index : 0];
    device_name_ = dev.info.name;
    device_info_ = dev.info.version + " | " + dev.info.vendor + " | driver " + dev.info.driver_version +
                   " | CU " + std::to_string(dev.info.compute_units) + " | VRAM " +
                   std::to_string(dev.info.global_mem_bytes / (1024ull * 1024ull)) + " MB";
    cl_int rc = CL_SUCCESS;
    cl_context_properties props[] = {CL_CONTEXT_PLATFORM, reinterpret_cast<cl_context_properties>(dev.platform), 0};
    im->ctx = im->api.CreateContext(props, 1, &dev.device, nullptr, nullptr, &rc);
    if (!im->ctx || rc != CL_SUCCESS) {
        error = im->err_text("clCreateContext", rc);
        shutdown();
        return false;
    }
    im->queue = im->api.CreateCommandQueue(im->ctx, dev.device, 0, &rc);
    if (!im->queue || rc != CL_SUCCESS) {
        error = im->err_text("clCreateCommandQueue", rc);
        shutdown();
        return false;
    }
    const char* src = kKernelSource;
    im->program = im->api.CreateProgramWithSource(im->ctx, 1, &src, nullptr, &rc);
    if (!im->program || rc != CL_SUCCESS) {
        error = im->err_text("clCreateProgramWithSource", rc);
        shutdown();
        return false;
    }
    rc = im->api.BuildProgram(im->program, 1, &dev.device, nullptr, nullptr, nullptr);
    if (rc != CL_SUCCESS) {
        size_t log_sz = 0;
        std::string log;
        if (im->api.GetProgramBuildInfo(im->program, dev.device, CL_PROGRAM_BUILD_LOG, 0, nullptr, &log_sz) == CL_SUCCESS &&
            log_sz > 0) {
            log.resize(log_sz);
            im->api.GetProgramBuildInfo(im->program, dev.device, CL_PROGRAM_BUILD_LOG, log_sz, log.data(), nullptr);
        }
        error = im->err_text("clBuildProgram", rc) + ": " + log;
        shutdown();
        return false;
    }
    im->k_predict = im->api.CreateKernel(im->program, "k_predict", &rc);
    if (!im->k_predict || rc != CL_SUCCESS) { error = im->err_text("clCreateKernel(k_predict)", rc); shutdown(); return false; }
    im->k_distance = im->api.CreateKernel(im->program, "k_distance", &rc);
    if (!im->k_distance || rc != CL_SUCCESS) { error = im->err_text("clCreateKernel(k_distance)", rc); shutdown(); return false; }

    vertex_count_ = vertex_count;
    im->n = vertex_count;
    im->stretch = pack_colored(stretch, vertex_count);
    im->bend = pack_colored(bend, vertex_count);
    im->zeros.assign(std::max<size_t>(1, stretch.size() + bend.size()), 0.0f);

    auto alloc = [&](cl_mem& m, size_t bytes, const void* host, const char* name) -> bool {
        m = im->make_buf(bytes, host, rc);
        if (!m || rc != CL_SUCCESS) {
            error = im->err_text(name, rc);
            return false;
        }
        return true;
    };
    const size_t n4 = static_cast<size_t>(vertex_count) * 4 * sizeof(float);
    const size_t nf = static_cast<size_t>(vertex_count) * sizeof(float);
    if (!alloc(im->pos, n4, nullptr, "pos buffer") || !alloc(im->prev, n4, nullptr, "prev buffer") ||
        !alloc(im->vel, n4, nullptr, "vel buffer") || !alloc(im->pin_targets, n4, nullptr, "pin_targets buffer") ||
        !alloc(im->grab_offsets, n4, nullptr, "grab_offsets buffer") ||
        !alloc(im->flags, static_cast<size_t>(vertex_count), nullptr, "flags buffer") ||
        !alloc(im->invm, nf, nullptr, "invm buffer") ||
        !alloc(im->lambda, im->zeros.size() * sizeof(float), nullptr, "lambda buffer")) {
        shutdown();
        return false;
    }
    auto alloc_constraints = [&](PackedConstraints& pc, cl_mem& ca, cl_mem& cb, cl_mem& crest, cl_mem& ccomp,
                                 cl_mem& cidx, const char* tag) -> bool {
        const size_t m = std::max<size_t>(1, pc.a.size());
        const size_t mi = std::max<size_t>(1, pc.indices.size());
        if (!alloc(ca, m * sizeof(uint32_t), pc.a.empty() ? nullptr : pc.a.data(), tag) ||
            !alloc(cb, m * sizeof(uint32_t), pc.b.empty() ? nullptr : pc.b.data(), tag) ||
            !alloc(crest, m * sizeof(float), pc.rest.empty() ? nullptr : pc.rest.data(), tag) ||
            !alloc(ccomp, m * sizeof(float), pc.compliance.empty() ? nullptr : pc.compliance.data(), tag) ||
            !alloc(cidx, mi * sizeof(uint32_t), pc.indices.empty() ? nullptr : pc.indices.data(), tag)) {
            return false;
        }
        return true;
    };
    if (!alloc_constraints(im->stretch, im->s_a, im->s_b, im->s_rest, im->s_comp, im->s_idx, "stretch") ||
        !alloc_constraints(im->bend, im->b_a, im->b_b, im->b_rest, im->b_comp, im->b_idx, "bend")) {
        shutdown();
        return false;
    }
    ready_ = true;
    return true;
}

bool OpenCLAccel::upload_state(const std::vector<float>& pos3, const std::vector<float>& prev3,
                               const std::vector<float>& vel3, const std::vector<float>& inv_mass,
                               const std::vector<float>& pin_targets3, const std::vector<float>& grab_offsets3,
                               const std::vector<uint8_t>& flags, float grab_target_x,
                               float grab_target_y, float grab_target_z, float grab_vel_x,
                               float grab_vel_y, float grab_vel_z, std::string& error) {
    if (!ready_ || !impl_) { error = "OpenCL accelerator not initialized"; return false; }
    const size_t n = vertex_count_;
    if (pos3.size() != n * 3 || prev3.size() != n * 3 || vel3.size() != n * 3 || inv_mass.size() != n ||
        pin_targets3.size() != n * 3 || grab_offsets3.size() != n * 3 || flags.size() != n) {
        error = "OpenCL upload_state: mismatched buffer sizes";
        return false;
    }
    auto& im = *impl_;
    pack4(pos3, im.tmp4_a);
    pack4(prev3, im.tmp4_b);
    pack4(vel3, im.tmp4_c);
    auto write = [&](cl_mem m, const void* data, size_t bytes, const char* what) -> bool {
        cl_int rc = im.api.EnqueueWriteBuffer(im.queue, m, CL_TRUE, 0, bytes, data, 0, nullptr, nullptr);
        if (rc != CL_SUCCESS) { error = im.err_text(what, rc); return false; }
        return true;
    };
    if (!write(im.pos, im.tmp4_a.data(), n * 4 * sizeof(float), "write pos") ||
        !write(im.prev, im.tmp4_b.data(), n * 4 * sizeof(float), "write prev") ||
        !write(im.vel, im.tmp4_c.data(), n * 4 * sizeof(float), "write vel")) return false;
    pack4(pin_targets3, im.tmp4_a);
    if (!write(im.pin_targets, im.tmp4_a.data(), n * 4 * sizeof(float), "write pin_targets")) return false;
    pack4(grab_offsets3, im.tmp4_b);
    if (!write(im.grab_offsets, im.tmp4_b.data(), n * 4 * sizeof(float), "write grab_offsets")) return false;
    if (!write(im.flags, flags.data(), n * sizeof(uint8_t), "write flags") ||
        !write(im.invm, inv_mass.data(), n * sizeof(float), "write invm")) return false;
    im.grab_target[0] = grab_target_x;
    im.grab_target[1] = grab_target_y;
    im.grab_target[2] = grab_target_z;
    im.grab_vel[0] = grab_vel_x;
    im.grab_vel[1] = grab_vel_y;
    im.grab_vel[2] = grab_vel_z;
    return true;
}

bool OpenCLAccel::predict(float h, float damp, float gx, float gy, float gz, bool grab_active,
                          float grab_from_x, float grab_from_y, float grab_from_z, float grab_alpha,
                          std::string& error) {
    if (!ready_ || !impl_) { error = "OpenCL accelerator not initialized"; return false; }
    auto& im = *impl_;
    cl_uint n = vertex_count_;
    float4_t g = {gx, gy, gz, 0.0f};
    float4_t t = {im.grab_target[0], im.grab_target[1], im.grab_target[2], 0.0f};
    float4_t gv = {im.grab_vel[0], im.grab_vel[1], im.grab_vel[2], 0.0f};
    float4_t gf = {grab_from_x, grab_from_y, grab_from_z, 0.0f};
    float ga = grab_alpha;
    cl_uint active = grab_active ? 1u : 0u;
    cl_int rc = CL_SUCCESS;
    rc |= im.api.SetKernelArg(im.k_predict, 0, sizeof(cl_mem), &im.pos);
    rc |= im.api.SetKernelArg(im.k_predict, 1, sizeof(cl_mem), &im.prev);
    rc |= im.api.SetKernelArg(im.k_predict, 2, sizeof(cl_mem), &im.vel);
    rc |= im.api.SetKernelArg(im.k_predict, 3, sizeof(cl_mem), &im.pin_targets);
    rc |= im.api.SetKernelArg(im.k_predict, 4, sizeof(cl_mem), &im.grab_offsets);
    rc |= im.api.SetKernelArg(im.k_predict, 5, sizeof(cl_mem), &im.flags);
    rc |= im.api.SetKernelArg(im.k_predict, 6, sizeof(float), &h);
    rc |= im.api.SetKernelArg(im.k_predict, 7, sizeof(float), &damp);
    rc |= im.api.SetKernelArg(im.k_predict, 8, sizeof(g), &g);
    rc |= im.api.SetKernelArg(im.k_predict, 9, sizeof(t), &t);
    rc |= im.api.SetKernelArg(im.k_predict, 10, sizeof(gv), &gv);
    rc |= im.api.SetKernelArg(im.k_predict, 11, sizeof(gf), &gf);
    rc |= im.api.SetKernelArg(im.k_predict, 12, sizeof(float), &ga);
    rc |= im.api.SetKernelArg(im.k_predict, 13, sizeof(cl_uint), &active);
    rc |= im.api.SetKernelArg(im.k_predict, 14, sizeof(cl_uint), &n);
    if (rc != CL_SUCCESS) { error = im.err_text("SetKernelArg(k_predict)", rc); return false; }
    size_t global = std::max<size_t>(1, vertex_count_);
    rc = im.api.EnqueueNDRangeKernel(im.queue, im.k_predict, 1, nullptr, &global, nullptr, 0, nullptr, nullptr);
    if (rc != CL_SUCCESS) { error = im.err_text("EnqueueNDRangeKernel(k_predict)", rc); return false; }
    return true;
}

bool OpenCLAccel::reset_lambdas(std::string& error) {
    if (!ready_ || !impl_) { error = "OpenCL accelerator not initialized"; return false; }
    auto& im = *impl_;
    const size_t bytes = im.zeros.size() * sizeof(float);
    if (im.api.EnqueueFillBuffer != nullptr) {
        // Device-side zero fill: no host->device copy of the lambda buffer each substep.
        const float zero = 0.0f;
        cl_int rc = im.api.EnqueueFillBuffer(im.queue, im.lambda, &zero, sizeof(float), 0, bytes,
                                             0, nullptr, nullptr);
        if (rc != CL_SUCCESS) { error = im.err_text("reset_lambdas(fill)", rc); return false; }
        return true;
    }
    cl_int rc = im.api.EnqueueWriteBuffer(im.queue, im.lambda, CL_TRUE, 0,
                                          bytes, im.zeros.data(), 0, nullptr, nullptr);
    if (rc != CL_SUCCESS) { error = im.err_text("reset_lambdas", rc); return false; }
    return true;
}

bool OpenCLAccel::solve_constraints(float h, std::string& error) {
    if (!ready_ || !impl_) { error = "OpenCL accelerator not initialized"; return false; }
    auto& im = *impl_;
    auto run_pack = [&](const PackedConstraints& pc, cl_mem ca, cl_mem cb, cl_mem crest, cl_mem ccomp,
                        cl_mem cidx, uint32_t lambda_base) -> bool {
        if (pc.groups.empty()) return true;
        for (const auto& g : pc.groups) {
            // cl_mem is an opaque pointer type; SetKernelArg expects pointer to the handle.
            cl_int rc = CL_SUCCESS;
            rc |= im.api.SetKernelArg(im.k_distance, 0, sizeof(cl_mem), &im.pos);
            rc |= im.api.SetKernelArg(im.k_distance, 1, sizeof(cl_mem), &im.lambda);
            rc |= im.api.SetKernelArg(im.k_distance, 2, sizeof(cl_mem), &ca);
            rc |= im.api.SetKernelArg(im.k_distance, 3, sizeof(cl_mem), &cb);
            rc |= im.api.SetKernelArg(im.k_distance, 4, sizeof(cl_mem), &crest);
            rc |= im.api.SetKernelArg(im.k_distance, 5, sizeof(cl_mem), &ccomp);
            rc |= im.api.SetKernelArg(im.k_distance, 6, sizeof(cl_mem), &im.invm);
            rc |= im.api.SetKernelArg(im.k_distance, 7, sizeof(cl_mem), &cidx);
            rc |= im.api.SetKernelArg(im.k_distance, 8, sizeof(cl_uint), &g.offset);
            rc |= im.api.SetKernelArg(im.k_distance, 9, sizeof(cl_uint), &g.count);
            rc |= im.api.SetKernelArg(im.k_distance, 10, sizeof(cl_uint), &lambda_base);
            rc |= im.api.SetKernelArg(im.k_distance, 11, sizeof(float), &h);
            if (rc != CL_SUCCESS) { error = im.err_text("SetKernelArg(k_distance)", rc); return false; }
            size_t global = std::max<size_t>(1, g.count);
            rc = im.api.EnqueueNDRangeKernel(im.queue, im.k_distance, 1, nullptr, &global, nullptr, 0, nullptr, nullptr);
            if (rc != CL_SUCCESS) { error = im.err_text("EnqueueNDRangeKernel(k_distance)", rc); return false; }
        }
        return true;
    };
    if (!run_pack(im.stretch, im.s_a, im.s_b, im.s_rest, im.s_comp, im.s_idx, 0)) return false;
    if (!run_pack(im.bend, im.b_a, im.b_b, im.b_rest, im.b_comp, im.b_idx,
                  static_cast<uint32_t>(im.stretch.a.size()))) return false;
    // No clFinish here: the command queue is in-order, so blocking reads/writes in
    // upload/download already synchronize. Finishing on every constraint iteration
    // only serialized host launch with device execution for no correctness gain.
    return true;
}

bool OpenCLAccel::download_state(std::vector<float>& pos3, std::vector<float>& prev3,
                                 std::vector<float>& vel3, std::string& error) {
    if (!ready_ || !impl_) { error = "OpenCL accelerator not initialized"; return false; }
    auto& im = *impl_;
    const size_t n = vertex_count_;
    im.tmp4_a.resize(n * 4);
    im.tmp4_b.resize(n * 4);
    im.tmp4_c.resize(n * 4);
    auto read = [&](cl_mem m, std::vector<float>& dst, const char* what) -> bool {
        cl_int rc = im.api.EnqueueReadBuffer(im.queue, m, CL_TRUE, 0, n * 4 * sizeof(float), dst.data(), 0, nullptr, nullptr);
        if (rc != CL_SUCCESS) { error = im.err_text(what, rc); return false; }
        return true;
    };
    if (!read(im.pos, im.tmp4_a, "read pos") || !read(im.prev, im.tmp4_b, "read prev") ||
        !read(im.vel, im.tmp4_c, "read vel")) return false;
    unpack4(im.tmp4_a, pos3);
    unpack4(im.tmp4_b, prev3);
    unpack4(im.tmp4_c, vel3);
    return true;
}

bool OpenCLAccel::download_positions(std::vector<float>& pos3, std::string& error) {
    if (!ready_ || !impl_) { error = "OpenCL accelerator not initialized"; return false; }
    auto& im = *impl_;
    im.tmp4_a.resize(static_cast<size_t>(vertex_count_) * 4);
    cl_int rc = im.api.EnqueueReadBuffer(im.queue, im.pos, CL_TRUE, 0, im.tmp4_a.size() * sizeof(float),
                                         im.tmp4_a.data(), 0, nullptr, nullptr);
    if (rc != CL_SUCCESS) { error = im.err_text("read pos", rc); return false; }
    unpack4(im.tmp4_a, pos3);
    return true;
}

bool OpenCLAccel::upload_positions(const std::vector<float>& pos3, std::string& error) {
    if (!ready_ || !impl_) { error = "OpenCL accelerator not initialized"; return false; }
    if (pos3.size() != static_cast<size_t>(vertex_count_) * 3) { error = "upload_positions size mismatch"; return false; }
    auto& im = *impl_;
    pack4(pos3, im.tmp4_a);
    cl_int rc = im.api.EnqueueWriteBuffer(im.queue, im.pos, CL_TRUE, 0, im.tmp4_a.size() * sizeof(float),
                                          im.tmp4_a.data(), 0, nullptr, nullptr);
    if (rc != CL_SUCCESS) { error = im.err_text("write pos", rc); return false; }
    return true;
}

bool OpenCLAccel::download_collision_state(std::vector<float>& pos3, std::vector<float>& prev3,
                                           std::string& error) {
    if (!ready_ || !impl_) { error = "OpenCL accelerator not initialized"; return false; }
    auto& im = *impl_;
    const size_t n = vertex_count_;
    im.tmp4_a.resize(n * 4);
    im.tmp4_b.resize(n * 4);
    auto read = [&](cl_mem m, std::vector<float>& dst, const char* what) -> bool {
        cl_int rc = im.api.EnqueueReadBuffer(im.queue, m, CL_TRUE, 0, n * 4 * sizeof(float), dst.data(), 0, nullptr, nullptr);
        if (rc != CL_SUCCESS) { error = im.err_text(what, rc); return false; }
        return true;
    };
    // Collision and pin handling only consume positions and previous positions.
    // Velocities are fetched separately after the final iteration.
    if (!read(im.pos, im.tmp4_a, "read pos") || !read(im.prev, im.tmp4_b, "read prev")) return false;
    unpack4(im.tmp4_a, pos3);
    unpack4(im.tmp4_b, prev3);
    return true;
}

bool OpenCLAccel::download_velocities(std::vector<float>& vel3, std::string& error) {
    if (!ready_ || !impl_) { error = "OpenCL accelerator not initialized"; return false; }
    auto& im = *impl_;
    im.tmp4_c.resize(static_cast<size_t>(vertex_count_) * 4);
    cl_int rc = im.api.EnqueueReadBuffer(im.queue, im.vel, CL_TRUE, 0, im.tmp4_c.size() * sizeof(float),
                                         im.tmp4_c.data(), 0, nullptr, nullptr);
    if (rc != CL_SUCCESS) { error = im.err_text("read vel", rc); return false; }
    unpack4(im.tmp4_c, vel3);
    return true;
}

bool OpenCLAccel::upload_velocities(const std::vector<float>& vel3, std::string& error) {
    if (!ready_ || !impl_) { error = "OpenCL accelerator not initialized"; return false; }
    if (vel3.size() != static_cast<size_t>(vertex_count_) * 3) { error = "upload_velocities size mismatch"; return false; }
    auto& im = *impl_;
    pack4(vel3, im.tmp4_c);
    cl_int rc = im.api.EnqueueWriteBuffer(im.queue, im.vel, CL_TRUE, 0, im.tmp4_c.size() * sizeof(float),
                                          im.tmp4_c.data(), 0, nullptr, nullptr);
    if (rc != CL_SUCCESS) { error = im.err_text("write vel", rc); return false; }
    return true;
}

bool OpenCLAccel::upload_motion(const std::vector<float>& pos3, const std::vector<float>& vel3,
                                std::string& error) {
    if (!upload_positions(pos3, error)) return false;
    if (vel3.size() != static_cast<size_t>(vertex_count_) * 3) { error = "upload_motion size mismatch"; return false; }
    auto& im = *impl_;
    pack4(vel3, im.tmp4_c);
    cl_int rc = im.api.EnqueueWriteBuffer(im.queue, im.vel, CL_TRUE, 0, im.tmp4_c.size() * sizeof(float),
                                          im.tmp4_c.data(), 0, nullptr, nullptr);
    if (rc != CL_SUCCESS) { error = im.err_text("write vel", rc); return false; }
    return true;
}

}  // namespace csp
