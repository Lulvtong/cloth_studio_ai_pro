#pragma once

#include <cstdint>
#include <memory>
#include <string>
#include <unordered_map>
#include <vector>

#include "csp/scene.h"

namespace csp {

class GpuBackend;

struct ClosestPoint {
    Vec3 q;
    double u = 0.0;  // barycentric weight of a
    double v = 0.0;  // barycentric weight of b
    double w = 0.0;  // barycentric weight of c
};

struct StepStats {
    double step_ms = 0.0;
    double constraint_ms = 0.0;
    double collision_ms = 0.0;
    int iterations = 0;
    int substeps = 0;
    int collision_iterations = 0;
    int slice_stride = 1;
    int quality_level = 0;
    double constraint_max_error = 0.0;
    // Quality diagnostics (computed after every step): stretch ratios relative
    // to rest length for regular stretch/shear edges, and seam residual errors.
    double stretch_max_ratio = 1.0;
    double stretch_min_ratio = 1.0;
    double stretch_mean_ratio = 1.0;
    double seam_max_error = 0.0;
    double seam_mean_error = 0.0;
    uint32_t stretch_constraint_count = 0;
    uint32_t shear_constraint_count = 0;
    uint32_t seam_constraint_count = 0;
    // Pre-correction penetration depth (metres) observed during this step.
    double collision_max_depth = 0.0;
    double self_collision_max_depth = 0.0;
    uint32_t collisions = 0;       // cloth vs collider (plane/sphere/mesh) contacts
    uint32_t self_collisions = 0;  // cloth vs cloth contacts
    bool gpu_used = false;
    bool stable = true;
};

// Self-contained CPU XPBD reference solver.
// Supports: gravity, uniform damping, distance stretch constraints,
// distance-based bending constraints, pinned vertices, plane/sphere/mesh
// colliders, spatial-hash cloth self-collision (vertex vs triangle), and
// an interactive mouse-grab patch constraint.
class Solver {
public:
    Solver();
    ~Solver();

    // backend: "cpu", "opencl" or "auto" (OpenCL when a GPU device is usable).
    bool init(const Scene& scene, const SimConfig& config, std::string& error,
              const std::string& backend = "cpu");
    // Test/diagnostic hook: run the normal setup with the CPU backend, then
    // attach an externally constructed GPU backend (used by runtime fault
    // injection and float32 reference tests). Production code uses init().
    bool init_with_gpu_backend(const Scene& scene, const SimConfig& config,
                               std::unique_ptr<GpuBackend> backend, std::string& error);
    bool update_mesh_collider(const std::string& id, const std::vector<float>& positions,
                              const std::vector<uint32_t>& triangles, std::string& error);
    bool update_mesh_collider_transform(const std::string& id, const double* matrix16, std::string& error);
    void reset();
    bool step(std::string& error);
    // Adaptive real-time quality: 0 = exact configured quality, 1 = half,
    // 2 = single substep, 3 = single-substep + sliced collisions,
    // 4 = minimal, 5 = ultra (every vertex updated every 4th frame).
    // Positions/velocities stay continuous across level changes; dt (simulated
    // time per frame) never changes.
    void set_quality_level(int level);
    int quality_level() const { return quality_level_; }

    // Interactive grab: pin the selected vertices to target + offsets while active.
    // On release the vertices keep the last grab velocity, so the cloth swings.
    void set_grab(const std::vector<uint32_t>& indices, const std::vector<Vec3>& offsets, const Vec3& target);
    void clear_grab();
    bool grab_active() const { return grab_.active; }

    const std::vector<float>& positions_f32() const { return frame_positions_; }
    const std::vector<float>& rest_positions_f32() const { return scene_.rest_positions; }
    uint32_t frame_index() const { return frame_index_; }
    double sim_time() const { return sim_time_; }
    const StepStats& stats() const { return stats_; }
    uint32_t vertex_count() const { return scene_.vertex_count(); }
    uint32_t triangle_count() const { return scene_.triangle_count(); }
    uint64_t topology_version() const { return scene_.topology_version; }
    bool initialized() const { return initialized_; }
    const SimConfig& config() const { return config_; }
    const Scene& scene() const { return scene_; }
    std::string backend_name() const { return backend_name_; }
    std::string backend_note() const { return backend_note_; }

private:
    // Hot-path constraint records keep only endpoints and rest length
    // (16 bytes). Compliance is static and read only when rebuilding the
    // per-step alpha/denominator cache, so it lives in separate cold arrays.
    struct StretchConstraint {
        uint32_t a = 0;
        uint32_t b = 0;
        double rest = 0.0;
    };
    struct BendConstraint {
        uint32_t a = 0;
        uint32_t b = 0;
        double rest = 0.0;
    };
    struct Affine4 {
        // Row-major 4x4, affine last row 0,0,0,1.
        double m[16] = {1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1};
    };
    struct TriangleMeshAccel {
        std::vector<Vec3> verts;
        std::vector<Vec3> prev_verts;
        bool prev_active = false;
        double prev_max_disp = 0.0;
        Affine4 pose;
        Affine4 inv_pose;
        Affine4 prev_pose;
        Affine4 inv_prev_pose;
        bool prev_pose_active = false;
        std::vector<uint32_t> tris;
        struct Node {
            Vec3 min;
            Vec3 max;
            int left = -1;
            int right = -1;
            uint32_t start = 0;
            uint32_t count = 0;
        };
        std::vector<Node> nodes;
        std::vector<uint32_t> order;
        void build(const CollisionObject& obj, const std::vector<Vec3>* previous = nullptr);
        int build_node(uint32_t start, uint32_t count);
        void query_point(const Vec3& p, double radius, std::vector<uint32_t>& out) const;
        void query_segment(const Vec3& p0, const Vec3& p1, double radius, std::vector<uint32_t>& out) const;
        // Return the single closest triangle to p (squared distance, or +inf when empty).
        // Best-first BVH pruning avoids enumerating every dense-mesh triangle inside a
        // large collision thickness (e.g. 0.1 m over a 500k-triangle body mesh).
        double query_closest(const Vec3& p, uint32_t& out_tri, ClosestPoint& out_cp) const;
    };
    struct GrabState {
        bool active = false;
        std::vector<uint32_t> indices;
        std::vector<Vec3> offsets;
        Vec3 target;
        Vec3 velocity;
    };

    void build_constraints();
    void prepare_constraint_cache();
    void build_mesh_accels();
    template <bool First, bool Final>
    void solve_stretch();
    template <bool First, bool Final>
    void solve_bend();
    void solve_colliders(bool sweep = true);
    void solve_self_collisions();
    void pin_special_vertices();
    void rebuild_self_grid();
    bool is_self_adjacent(uint32_t v, uint32_t a, uint32_t b, uint32_t c) const;
    void rebuild_f32();
    bool check_finite(std::string& error) const;
    bool run_gpu_step(int substeps, int iterations, int col_iters, double h, double damp_factor,
                      std::string& error);
    std::unique_ptr<GpuBackend> gpu_;
    bool gpu_ready_ = false;
    std::string backend_name_ = "cpu";
    std::string backend_note_;
    int quality_level_ = 0;
    int slice_stride_ = 1;
    uint32_t slice_offset_ = 0;
    std::vector<uint32_t> collider_candidates_;

    Scene scene_;
    SimConfig config_;
    std::vector<Vec3> pos_;
    std::vector<Vec3> prev_;
    std::vector<Vec3> vel_;
    std::vector<Vec3> pin_targets_;
    std::vector<uint8_t> pinned_;
    std::vector<double> inv_mass_;
    std::vector<StretchConstraint> stretch_;
    std::vector<BendConstraint> bend_;
    std::vector<double> stretch_compliance_;
    std::vector<double> bend_compliance_;
    // Partition of stretch_ after build_constraints(): [0, edge_count_) regular
    // triangle edges, then seams (rest=0), then shear diagonals (rest>0).
    size_t edge_constraint_count_ = 0;
    size_t seam_constraint_begin_ = 0;
    size_t seam_constraint_count_ = 0;
    size_t shear_constraint_begin_ = 0;
    size_t shear_constraint_count_ = 0;
    std::vector<double> lambda_stretch_;
    std::vector<double> lambda_bend_;
    // Per-constraint constants cached for the current substep h. The CPU XPBD
    // kernels otherwise recompute compliance/h^2 and 1/(wsum+alpha) for every
    // constraint on every iteration (two extra divisions in the hot loop).
    std::vector<double> stretch_alpha_;
    std::vector<double> stretch_inv_denom_;
    std::vector<double> bend_alpha_;
    std::vector<double> bend_inv_denom_;
    double constraint_cache_h_ = -1.0;
    std::vector<double> stretch_inv_rest_;
    std::vector<uint32_t> pinned_indices_;
    std::vector<Vec3> contact_normal_;
    std::vector<uint8_t> contact_flag_;
    std::vector<std::vector<uint32_t>> vertex_adj_;
    std::vector<TriangleMeshAccel> mesh_accels_;
    std::vector<int> collision_accel_;  // scene_.collisions index -> mesh_accels_ index
    // Self-collision spatial hash (flat open-addressing hash + CSR cell lists,
    // rebuilt per pass). The hash table maps a cell key to a dense cell id; each
    // cell's triangles live contiguously in self_grid_cell_tris_ (stored in
    // insertion order and traversed backwards to preserve the old LIFO order).
    struct SelfTriRange {
        uint32_t tri = 0;
        int64_t x0 = 0, y0 = 0, z0 = 0;
        int64_t x1 = 0, y1 = 0, z1 = 0;
        bool centroid = false;
    };
    std::vector<int32_t> self_grid_head_;
    std::vector<uint64_t> self_grid_cell_keys_;
    std::vector<uint32_t> self_grid_cell_offsets_;
    std::vector<uint32_t> self_grid_cell_tris_;
    std::vector<SelfTriRange> self_tri_ranges_;
    std::vector<Vec3> self_tri_min_;
    std::vector<Vec3> self_tri_max_;
    std::vector<uint32_t> self_candidates_;
    std::vector<int> self_seen_;
    int self_seen_gen_ = 0;
    double self_cell_ = 0.05;
    double avg_edge_ = 0.05;
    GrabState grab_;
    bool grab_has_step_target_ = false;
    Vec3 grab_step_start_target_;
    std::vector<uint8_t> grabbed_;
    std::vector<Vec3> grab_offset_by_vertex_;
    std::vector<float> frame_positions_;
    uint32_t frame_index_ = 0;
    double sim_time_ = 0.0;
    double current_h_ = 1.0 / 60.0;
    StepStats stats_;
    bool initialized_ = false;
};

}  // namespace csp
