#pragma once

#include <cstdint>
#include <string>
#include <vector>

#include "csp/gpu_backend.h"

namespace csp {

struct OpenCLDeviceInfo {
    int index = 0;
    std::string name;
    std::string vendor;
    std::string version;
    std::string driver_version;
    uint64_t global_mem_bytes = 0;
    uint32_t compute_units = 0;
    std::string platform;
};

// Enumerate available OpenCL GPU devices (cross-vendor: NVIDIA/AMD/Intel via
// the system OpenCL runtime, no CUDA SDK needed). Never throws.
bool list_opencl_devices(std::vector<OpenCLDeviceInfo>& out, std::string& error);

// OpenCL 1.2 distance-constraint accelerator. Constraints are graph-colored on
// the host so every work-item in a color pass touches disjoint vertices and
// writes its own lambda slot, reproducing Gauss-Seidel XPBD without atomics.
class OpenCLAccel final : public GpuBackend {
public:
    OpenCLAccel();
    ~OpenCLAccel();
    OpenCLAccel(const OpenCLAccel&) = delete;
    OpenCLAccel& operator=(const OpenCLAccel&) = delete;

    bool init(uint32_t vertex_count, const std::vector<GpuEdgeConstraint>& stretch,
              const std::vector<GpuEdgeConstraint>& bend, std::string& error,
              int device_index = -1);
    void shutdown();
    bool available() const override { return ready_; }
    std::string device_name() const override { return device_name_; }
    std::string device_info() const override { return device_info_; }
    const char* backend_kind() const override { return "opencl"; }

    // Upload complete vertex state for one simulation step.
    bool upload_state(const std::vector<float>& pos3, const std::vector<float>& prev3,
                      const std::vector<float>& vel3, const std::vector<float>& inv_mass,
                      const std::vector<float>& pin_targets3, const std::vector<float>& grab_offsets3,
                      const std::vector<uint8_t>& flags, float grab_target_x, float grab_target_y,
                      float grab_target_z, float grab_vel_x, float grab_vel_y, float grab_vel_z,
                      std::string& error);
    bool predict(float h, float damp, float gx, float gy, float gz, bool grab_active,
                 float grab_from_x, float grab_from_y, float grab_from_z, float grab_alpha,
                 std::string& error);
    bool reset_lambdas(std::string& error);
    bool solve_constraints(float h, std::string& error);
    bool download_state(std::vector<float>& pos3, std::vector<float>& prev3,
                        std::vector<float>& vel3, std::string& error);
    bool download_positions(std::vector<float>& pos3, std::string& error);
    bool upload_positions(const std::vector<float>& pos3, std::string& error);
    bool upload_motion(const std::vector<float>& pos3, const std::vector<float>& vel3,
                       std::string& error);
    // Partial-transfer fast paths: skip pos/prev or vel when only one side changed.
    bool download_collision_state(std::vector<float>& pos3, std::vector<float>& prev3,
                                  std::string& error) override;
    bool download_velocities(std::vector<float>& vel3, std::string& error) override;
    bool upload_velocities(const std::vector<float>& vel3, std::string& error) override;

private:
    struct Impl;
    Impl* impl_ = nullptr;
    bool ready_ = false;
    uint32_t vertex_count_ = 0;
    std::string device_name_;
    std::string device_info_;
};

}  // namespace csp
