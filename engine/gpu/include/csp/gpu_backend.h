#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace csp {

struct GpuEdgeConstraint {
    uint32_t a = 0;
    uint32_t b = 0;
    float rest = 0.0f;
    float compliance = 0.0f;
};

// Unified GPU compute backend interface (P0-03).
// Solver only talks to this abstraction; concrete backends (OpenCL today,
// CUDA / Vulkan Compute later) implement the same data-resident lifecycle:
//   init -> upload_state -> [predict -> research -> solve_constraints]* -> download_*
// CPU always remains the reference path and fallback.
class GpuBackend {
public:
    virtual ~GpuBackend() = default;

    virtual bool init(uint32_t vertex_count, const std::vector<GpuEdgeConstraint>& stretch,
                      const std::vector<GpuEdgeConstraint>& bend, std::string& error,
                      int device_index = -1) = 0;
    virtual void shutdown() = 0;
    virtual bool available() const = 0;
    virtual std::string device_name() const = 0;
    virtual std::string device_info() const = 0;
    virtual const char* backend_kind() const = 0;

    virtual bool upload_state(const std::vector<float>& pos3, const std::vector<float>& prev3,
                              const std::vector<float>& vel3, const std::vector<float>& inv_mass,
                              const std::vector<float>& pin_targets3, const std::vector<float>& grab_offsets3,
                              const std::vector<uint8_t>& flags, float grab_target_x, float grab_target_y,
                              float grab_target_z, float grab_vel_x, float grab_vel_y, float grab_vel_z,
                              std::string& error) = 0;
    virtual bool predict(float h, float damp, float gx, float gy, float gz, bool grab_active,
                         float grab_from_x, float grab_from_y, float grab_from_z, float grab_alpha,
                         std::string& error) = 0;
    virtual bool reset_lambdas(std::string& error) = 0;
    virtual bool solve_constraints(float h, std::string& error) = 0;
    virtual bool download_state(std::vector<float>& pos3, std::vector<float>& prev3,
                                std::vector<float>& vel3, std::string& error) = 0;
    virtual bool download_positions(std::vector<float>& pos3, std::string& error) = 0;
    virtual bool upload_positions(const std::vector<float>& pos3, std::string& error) = 0;
    virtual bool upload_motion(const std::vector<float>& pos3, const std::vector<float>& vel3,
                               std::string& error) = 0;

    // Optional partial-transfer fast paths. They avoid downloading/uploading
    // buffers that are unchanged between the solver's collision pass and the
    // next substep. Returning false means "not implemented", and Solver falls
    // back to the full download_state / upload_motion calls above.
    virtual bool download_collision_state(std::vector<float>& pos3, std::vector<float>& prev3,
                                          std::string& error) {
        (void)pos3;
        (void)prev3;
        error.clear();
        return false;
    }
    virtual bool download_velocities(std::vector<float>& vel3, std::string& error) {
        (void)vel3;
        error.clear();
        return false;
    }
    virtual bool upload_velocities(const std::vector<float>& vel3, std::string& error) {
        (void)vel3;
        error.clear();
        return false;
    }
};

}  // namespace csp
