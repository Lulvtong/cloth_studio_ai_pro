#pragma once

#include <array>
#include <cstdint>
#include <string>
#include <vector>

#include "csp/gpu_backend.h"

namespace csp {

// Test-only float32 reference implementation of the GPU backend contract.
// It mirrors the OpenCL kernel arithmetic (predict + distance XPBD) on the CPU
// and supports deterministic fault injection at every backend method. It is
// used by --self-test and by the `CSP_TEST_GPU_SIM=1` server test hook; it is
// NOT a production GPU backend and performs no OpenCL calls.
class FloatCpuGpuBackend final : public GpuBackend {
public:
    enum class Stage : int {
        None = 0,
        Init,
        UploadState,
        Predict,
        ResetLambdas,
        SolveConstraints,
        DownloadCollisionState,
        DownloadState,
        UploadPositions,
        DownloadVelocities,
        UploadVelocities,
        UploadMotion,
        Count
    };

    FloatCpuGpuBackend() = default;
    ~FloatCpuGpuBackend() override = default;

    // spec: "<stage>[:after_successful_steps[:call_in_failing_step]]"
    // e.g. "predict:2:1" fails the first predict call in the 3rd step.
    // Returns false (and leaves the backend unarmed) on an unknown stage.
    bool configure_fault_from_string(const std::string& spec);
    void arm_fault(Stage stage, int after_successful_steps, int call_in_failing_step = 1);
    void clear_fault();
    void set_fast_paths_enabled(bool enabled) { fast_paths_enabled_ = enabled; }
    void set_fail_init(bool fail) { fail_init_ = fail; }

    int method_calls(Stage stage) const;
    int step_index() const { return step_index_; }
    bool fault_triggered() const { return fault_triggered_; }
    static std::string stage_name(Stage stage);

    bool init(uint32_t vertex_count, const std::vector<GpuEdgeConstraint>& stretch,
              const std::vector<GpuEdgeConstraint>& bend, std::string& error,
              int device_index = -1) override;
    void shutdown() override;
    bool available() const override { return ready_; }
    std::string device_name() const override { return "FloatCpuGpuBackend"; }
    std::string device_info() const override {
        return "test-only float32 reference of OpenCL GPU pipeline (no OpenCL device)";
    }
    const char* backend_kind() const override { return "opencl"; }

    bool upload_state(const std::vector<float>& pos3, const std::vector<float>& prev3,
                      const std::vector<float>& vel3, const std::vector<float>& inv_mass,
                      const std::vector<float>& pin_targets3, const std::vector<float>& grab_offsets3,
                      const std::vector<uint8_t>& flags, float grab_target_x, float grab_target_y,
                      float grab_target_z, float grab_vel_x, float grab_vel_y, float grab_vel_z,
                      std::string& error) override;
    bool predict(float h, float damp, float gx, float gy, float gz, bool grab_active,
                 float grab_from_x, float grab_from_y, float grab_from_z, float grab_alpha,
                 std::string& error) override;
    bool reset_lambdas(std::string& error) override;
    bool solve_constraints(float h, std::string& error) override;
    bool download_state(std::vector<float>& pos3, std::vector<float>& prev3,
                        std::vector<float>& vel3, std::string& error) override;
    bool download_positions(std::vector<float>& pos3, std::string& error) override;
    bool upload_positions(const std::vector<float>& pos3, std::string& error) override;
    bool upload_motion(const std::vector<float>& pos3, const std::vector<float>& vel3,
                       std::string& error) override;
    bool download_collision_state(std::vector<float>& pos3, std::vector<float>& prev3,
                                  std::string& error) override;
    bool download_velocities(std::vector<float>& vel3, std::string& error) override;
    bool upload_velocities(const std::vector<float>& vel3, std::string& error) override;

private:
    struct F4 {
        float x = 0.0f, y = 0.0f, z = 0.0f, w = 0.0f;
    };

    bool tick(Stage stage, std::string& error);
    void pack(const std::vector<float>& src3, std::vector<F4>& dst) const;
    void unpack(const std::vector<F4>& src, std::vector<float>& dst3) const;
    bool check_size(const std::vector<float>& v3, const char* what, std::string& error) const;
    void solve_pack(const std::vector<GpuEdgeConstraint>& cs, uint32_t lambda_base, float h);
    static bool parse_stage(const std::string& name, Stage& out);

    bool ready_ = false;
    bool fast_paths_enabled_ = true;
    bool fail_init_ = false;
    uint32_t n_ = 0;
    std::vector<GpuEdgeConstraint> stretch_;
    std::vector<GpuEdgeConstraint> bend_;
    std::vector<F4> pos_, prev_, vel_, pin_targets_, grab_offsets_;
    std::vector<float> inv_mass_, lambda_;
    std::vector<uint8_t> flags_;
    float grab_target_[3] = {0.0f, 0.0f, 0.0f};
    float grab_vel_[3] = {0.0f, 0.0f, 0.0f};

    Stage fault_stage_ = Stage::None;
    int fault_after_steps_ = 0;
    int fault_call_in_step_ = 1;
    bool fault_triggered_ = false;
    int step_index_ = 0;
    std::array<int, static_cast<int>(Stage::Count)> calls_this_step_{};
    std::array<int, static_cast<int>(Stage::Count)> total_calls_{};
};

}  // namespace csp
