#include "csp/float_test_gpu.h"

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <sstream>

namespace csp {
namespace {

std::vector<std::string> split_colon(const std::string& spec) {
    std::vector<std::string> out;
    std::stringstream ss(spec);
    std::string item;
    while (std::getline(ss, item, ':')) out.push_back(item);
    return out;
}

}  // namespace

std::string FloatCpuGpuBackend::stage_name(Stage stage) {
    switch (stage) {
        case Stage::Init: return "init";
        case Stage::UploadState: return "upload_state";
        case Stage::Predict: return "predict";
        case Stage::ResetLambdas: return "reset_lambdas";
        case Stage::SolveConstraints: return "solve_constraints";
        case Stage::DownloadCollisionState: return "download_collision_state";
        case Stage::DownloadState: return "download_state";
        case Stage::UploadPositions: return "upload_positions";
        case Stage::DownloadVelocities: return "download_velocities";
        case Stage::UploadVelocities: return "upload_velocities";
        case Stage::UploadMotion: return "upload_motion";
        default: return "none";
    }
}

bool FloatCpuGpuBackend::parse_stage(const std::string& name, Stage& out) {
    for (int i = static_cast<int>(Stage::Init); i < static_cast<int>(Stage::Count); ++i) {
        const Stage s = static_cast<Stage>(i);
        if (name == stage_name(s)) {
            out = s;
            return true;
        }
    }
    return false;
}

bool FloatCpuGpuBackend::configure_fault_from_string(const std::string& spec) {
    clear_fault();
    const auto parts = split_colon(spec);
    if (parts.empty() || parts[0].empty()) return false;
    Stage stage = Stage::None;
    if (!parse_stage(parts[0], stage)) return false;
    int after = 0;
    int call = 1;
    try {
        if (parts.size() >= 2 && !parts[1].empty()) after = std::max(0, std::stoi(parts[1]));
        if (parts.size() >= 3 && !parts[2].empty()) call = std::max(1, std::stoi(parts[2]));
    } catch (...) {
        return false;
    }
    arm_fault(stage, after, call);
    return true;
}

void FloatCpuGpuBackend::arm_fault(Stage stage, int after_successful_steps, int call_in_failing_step) {
    fault_stage_ = stage;
    fault_after_steps_ = std::max(0, after_successful_steps);
    fault_call_in_step_ = std::max(1, call_in_failing_step);
    fault_triggered_ = false;
}

void FloatCpuGpuBackend::clear_fault() {
    fault_stage_ = Stage::None;
    fault_after_steps_ = 0;
    fault_call_in_step_ = 1;
    fault_triggered_ = false;
}

int FloatCpuGpuBackend::method_calls(Stage stage) const {
    const int idx = static_cast<int>(stage);
    if (idx < 0 || idx >= static_cast<int>(Stage::Count)) return 0;
    return total_calls_[static_cast<size_t>(idx)];
}

bool FloatCpuGpuBackend::tick(Stage stage, std::string& error) {
    const int idx = static_cast<int>(stage);
    if (idx < 0 || idx >= static_cast<int>(Stage::Count)) return true;
    ++calls_this_step_[static_cast<size_t>(idx)];
    ++total_calls_[static_cast<size_t>(idx)];
    // step_index_ is incremented at the end of upload_state, so methods after
    // upload_state in the same solver step still belong to step_index_ - 1.
    const int effective_step = step_index_ - (stage == Stage::UploadState ? 0 : 1);
    if (fault_stage_ == stage && effective_step == fault_after_steps_ &&
        calls_this_step_[static_cast<size_t>(idx)] == fault_call_in_step_) {
        fault_triggered_ = true;
        error = "injected fault at " + stage_name(stage) + " (step " + std::to_string(effective_step + 1) +
                ", call " + std::to_string(calls_this_step_[static_cast<size_t>(idx)]) + ")";
        return false;
    }
    return true;
}

bool FloatCpuGpuBackend::check_size(const std::vector<float>& v3, const char* what,
                                    std::string& error) const {
    if (v3.size() != static_cast<size_t>(n_) * 3) {
        error = std::string(what) + " size mismatch";
        return false;
    }
    return true;
}

void FloatCpuGpuBackend::pack(const std::vector<float>& src3, std::vector<F4>& dst) const {
    dst.resize(n_);
    for (uint32_t i = 0; i < n_; ++i) {
        dst[i] = {src3[i * 3 + 0], src3[i * 3 + 1], src3[i * 3 + 2], 0.0f};
    }
}

void FloatCpuGpuBackend::unpack(const std::vector<F4>& src, std::vector<float>& dst3) const {
    dst3.resize(static_cast<size_t>(n_) * 3);
    for (uint32_t i = 0; i < n_; ++i) {
        dst3[i * 3 + 0] = src[i].x;
        dst3[i * 3 + 1] = src[i].y;
        dst3[i * 3 + 2] = src[i].z;
    }
}

bool FloatCpuGpuBackend::init(uint32_t vertex_count, const std::vector<GpuEdgeConstraint>& stretch,
                              const std::vector<GpuEdgeConstraint>& bend, std::string& error,
                              int device_index) {
    (void)device_index;
    shutdown();
    if (fail_init_ || fault_stage_ == Stage::Init) {
        error = "injected fault at init";
        fault_triggered_ = true;
        return false;
    }
    if (vertex_count == 0) {
        error = "FloatCpuGpuBackend: zero vertices";
        return false;
    }
    n_ = vertex_count;
    stretch_ = stretch;
    bend_ = bend;
    pos_.assign(n_, {});
    prev_.assign(n_, {});
    vel_.assign(n_, {});
    pin_targets_.assign(n_, {});
    grab_offsets_.assign(n_, {});
    inv_mass_.assign(n_, 0.0f);
    flags_.assign(n_, 0);
    lambda_.assign(stretch_.size() + bend_.size(), 0.0f);
    step_index_ = 0;
    calls_this_step_.fill(0);
    ready_ = true;
    return true;
}

void FloatCpuGpuBackend::shutdown() {
    ready_ = false;
    n_ = 0;
    stretch_.clear();
    bend_.clear();
    pos_.clear();
    prev_.clear();
    vel_.clear();
    pin_targets_.clear();
    grab_offsets_.clear();
    inv_mass_.clear();
    flags_.clear();
    lambda_.clear();
}

bool FloatCpuGpuBackend::upload_state(const std::vector<float>& pos3, const std::vector<float>& prev3,
                                      const std::vector<float>& vel3, const std::vector<float>& inv_mass,
                                      const std::vector<float>& pin_targets3,
                                      const std::vector<float>& grab_offsets3,
                                      const std::vector<uint8_t>& flags, float grab_target_x,
                                      float grab_target_y, float grab_target_z, float grab_vel_x,
                                      float grab_vel_y, float grab_vel_z, std::string& error) {
    if (!ready_) { error = "FloatCpuGpuBackend not initialized"; return false; }
    calls_this_step_.fill(0);
    if (!tick(Stage::UploadState, error)) return false;
    if (!check_size(pos3, "upload_state pos", error) || !check_size(prev3, "upload_state prev", error) ||
        !check_size(vel3, "upload_state vel", error) || !check_size(pin_targets3, "upload_state pin", error) ||
        !check_size(grab_offsets3, "upload_state grab", error)) {
        return false;
    }
    if (inv_mass.size() != n_ || flags.size() != n_) {
        error = "upload_state vertex array size mismatch";
        return false;
    }
    pack(pos3, pos_);
    pack(prev3, prev_);
    pack(vel3, vel_);
    pack(pin_targets3, pin_targets_);
    pack(grab_offsets3, grab_offsets_);
    inv_mass_ = inv_mass;
    flags_ = flags;
    grab_target_[0] = grab_target_x;
    grab_target_[1] = grab_target_y;
    grab_target_[2] = grab_target_z;
    grab_vel_[0] = grab_vel_x;
    grab_vel_[1] = grab_vel_y;
    grab_vel_[2] = grab_vel_z;
    ++step_index_;
    return true;
}

bool FloatCpuGpuBackend::predict(float h, float damp, float gx, float gy, float gz, bool grab_active,
                                 float grab_from_x, float grab_from_y, float grab_from_z, float grab_alpha,
                                 std::string& error) {
    if (!ready_) { error = "FloatCpuGpuBackend not initialized"; return false; }
    if (!tick(Stage::Predict, error)) return false;
    for (uint32_t i = 0; i < n_; ++i) {
        const uint8_t f = flags_[i];
        if (f & 1) {
            F4 p = pin_targets_[i];
            p.w = 0.0f;
            pos_[i] = p;
            prev_[i] = p;
            vel_[i] = {0.0f, 0.0f, 0.0f, 0.0f};
            continue;
        }
        if ((f & 2) && grab_active) {
            const float bx = grab_from_x + (static_cast<float>(grab_target_[0]) - grab_from_x) * grab_alpha;
            const float by = grab_from_y + (static_cast<float>(grab_target_[1]) - grab_from_y) * grab_alpha;
            const float bz = grab_from_z + (static_cast<float>(grab_target_[2]) - grab_from_z) * grab_alpha;
            F4 p{bx + grab_offsets_[i].x, by + grab_offsets_[i].y, bz + grab_offsets_[i].z, 0.0f};
            prev_[i] = pos_[i];
            pos_[i] = p;
            vel_[i] = {grab_vel_[0], grab_vel_[1], grab_vel_[2], 0.0f};
            continue;
        }
        F4 v = vel_[i];
        v.x += gx * h;
        v.y += gy * h;
        v.z += gz * h;
        v.w = 0.0f;
        v.x *= damp;
        v.y *= damp;
        v.z *= damp;
        prev_[i] = pos_[i];
        F4 p = pos_[i];
        p.x += v.x * h;
        p.y += v.y * h;
        p.z += v.z * h;
        p.w = 0.0f;
        pos_[i] = p;
        vel_[i] = v;
    }
    return true;
}

bool FloatCpuGpuBackend::reset_lambdas(std::string& error) {
    if (!ready_) { error = "FloatCpuGpuBackend not initialized"; return false; }
    if (!tick(Stage::ResetLambdas, error)) return false;
    std::fill(lambda_.begin(), lambda_.end(), 0.0f);
    return true;
}

void FloatCpuGpuBackend::solve_pack(const std::vector<GpuEdgeConstraint>& cs, uint32_t lambda_base,
                                    float h) {
    for (size_t ci = 0; ci < cs.size(); ++ci) {
        const GpuEdgeConstraint& c = cs[ci];
        F4 pa = pos_[c.a];
        F4 pb = pos_[c.b];
        const float dx = pb.x - pa.x;
        const float dy = pb.y - pa.y;
        const float dz = pb.z - pa.z;
        const float len = std::sqrt(dx * dx + dy * dy + dz * dz);
        if (len < 1e-7f) continue;
        const float wa = inv_mass_[c.a];
        const float wb = inv_mass_[c.b];
        const float wsum = wa + wb;
        if (wsum <= 0.0f) continue;
        const float nx = dx / len;
        const float ny = dy / len;
        const float nz = dz / len;
        const float C = len - c.rest;
        const float alpha = c.compliance / (h * h);
        const size_t li = static_cast<size_t>(lambda_base) + ci;
        const float lam = lambda_[li];
        const float dl = (-C - alpha * lam) / (wsum + alpha);
        lambda_[li] = lam + dl;
        if (wa > 0.0f) {
            pa.x -= nx * dl * wa;
            pa.y -= ny * dl * wa;
            pa.z -= nz * dl * wa;
            pa.w = 0.0f;
            pos_[c.a] = pa;
        }
        if (wb > 0.0f) {
            pb.x += nx * dl * wb;
            pb.y += ny * dl * wb;
            pb.z += nz * dl * wb;
            pb.w = 0.0f;
            pos_[c.b] = pb;
        }
    }
}

bool FloatCpuGpuBackend::solve_constraints(float h, std::string& error) {
    if (!ready_) { error = "FloatCpuGpuBackend not initialized"; return false; }
    if (!tick(Stage::SolveConstraints, error)) return false;
    solve_pack(stretch_, 0, h);
    solve_pack(bend_, static_cast<uint32_t>(stretch_.size()), h);
    return true;
}

bool FloatCpuGpuBackend::download_state(std::vector<float>& pos3, std::vector<float>& prev3,
                                        std::vector<float>& vel3, std::string& error) {
    if (!ready_) { error = "FloatCpuGpuBackend not initialized"; return false; }
    if (!tick(Stage::DownloadState, error)) return false;
    unpack(pos_, pos3);
    unpack(prev_, prev3);
    unpack(vel_, vel3);
    return true;
}

bool FloatCpuGpuBackend::download_positions(std::vector<float>& pos3, std::string& error) {
    if (!ready_) { error = "FloatCpuGpuBackend not initialized"; return false; }
    unpack(pos_, pos3);
    return true;
}

bool FloatCpuGpuBackend::upload_positions(const std::vector<float>& pos3, std::string& error) {
    if (!ready_) { error = "FloatCpuGpuBackend not initialized"; return false; }
    if (!tick(Stage::UploadPositions, error)) return false;
    if (!check_size(pos3, "upload_positions", error)) return false;
    pack(pos3, pos_);
    return true;
}

bool FloatCpuGpuBackend::upload_motion(const std::vector<float>& pos3, const std::vector<float>& vel3,
                                       std::string& error) {
    if (!ready_) { error = "FloatCpuGpuBackend not initialized"; return false; }
    if (!tick(Stage::UploadMotion, error)) return false;
    if (!check_size(pos3, "upload_motion pos", error) || !check_size(vel3, "upload_motion vel", error)) {
        return false;
    }
    pack(pos3, pos_);
    pack(vel3, vel_);
    return true;
}

bool FloatCpuGpuBackend::download_collision_state(std::vector<float>& pos3, std::vector<float>& prev3,
                                                  std::string& error) {
    if (!fast_paths_enabled_) {
        error.clear();
        return false;
    }
    if (!ready_) { error = "FloatCpuGpuBackend not initialized"; return false; }
    if (!tick(Stage::DownloadCollisionState, error)) return false;
    unpack(pos_, pos3);
    unpack(prev_, prev3);
    return true;
}

bool FloatCpuGpuBackend::download_velocities(std::vector<float>& vel3, std::string& error) {
    if (!fast_paths_enabled_) {
        error.clear();
        return false;
    }
    if (!ready_) { error = "FloatCpuGpuBackend not initialized"; return false; }
    if (!tick(Stage::DownloadVelocities, error)) return false;
    unpack(vel_, vel3);
    return true;
}

bool FloatCpuGpuBackend::upload_velocities(const std::vector<float>& vel3, std::string& error) {
    if (!fast_paths_enabled_) {
        error.clear();
        return false;
    }
    if (!ready_) { error = "FloatCpuGpuBackend not initialized"; return false; }
    if (!tick(Stage::UploadVelocities, error)) return false;
    if (!check_size(vel3, "upload_velocities", error)) return false;
    pack(vel3, vel_);
    return true;
}

}  // namespace csp
