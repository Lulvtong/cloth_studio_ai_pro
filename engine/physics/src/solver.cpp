#include "csp/solver.h"

#include "csp/float_test_gpu.h"
#include "csp/gpu_backend.h"
#include "csp/opencl_accel.h"

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <numeric>
#include <unordered_map>

namespace csp {
namespace {
using Clock = std::chrono::steady_clock;

double ms_between(Clock::time_point a, Clock::time_point b) {
    return std::chrono::duration<double, std::milli>(b - a).count();
}

uint64_t edge_key(uint32_t a, uint32_t b) {
    uint32_t lo = std::min(a, b);
    uint32_t hi = std::max(a, b);
    return (static_cast<uint64_t>(lo) << 32) | static_cast<uint64_t>(hi);
}

struct AffineOps {
    static Vec3 point(const double* m, const Vec3& p) {
        return Vec3{m[0] * p.x + m[1] * p.y + m[2] * p.z + m[3],
                    m[4] * p.x + m[5] * p.y + m[6] * p.z + m[7],
                    m[8] * p.x + m[9] * p.y + m[10] * p.z + m[11]};
    }
    static Vec3 dir(const double* m, const Vec3& v) {
        return Vec3{m[0] * v.x + m[1] * v.y + m[2] * v.z,
                    m[4] * v.x + m[5] * v.y + m[6] * v.z,
                    m[8] * v.x + m[9] * v.y + m[10] * v.z};
    }
    static Vec3 normal_from_inv(const double* inv, const Vec3& n) {
        Vec3 r{inv[0] * n.x + inv[4] * n.y + inv[8] * n.z,
               inv[1] * n.x + inv[5] * n.y + inv[9] * n.z,
               inv[2] * n.x + inv[6] * n.y + inv[10] * n.z};
        double l = length(r);
        if (l < 1e-12) return n;
        return r * (1.0 / l);
    }
    static bool invert(const double* m, double* out) {
        double a[4][8];
        for (int r = 0; r < 4; ++r) {
            for (int c = 0; c < 4; ++c) a[r][c] = m[r * 4 + c];
            for (int c = 0; c < 4; ++c) a[r][4 + c] = (r == c) ? 1.0 : 0.0;
        }
        for (int col = 0; col < 4; ++col) {
            int piv = col;
            double best = std::fabs(a[col][col]);
            for (int r = col + 1; r < 4; ++r) {
                double v = std::fabs(a[r][col]);
                if (v > best) { best = v; piv = r; }
            }
            if (best < 1e-14) return false;
            if (piv != col) {
                for (int c = 0; c < 8; ++c) std::swap(a[col][c], a[piv][c]);
            }
            const double invp = 1.0 / a[col][col];
            for (int c = 0; c < 8; ++c) a[col][c] *= invp;
            for (int r = 0; r < 4; ++r) {
                if (r == col) continue;
                const double f = a[r][col];
                if (f == 0.0) continue;
                for (int c = 0; c < 8; ++c) a[r][c] -= f * a[col][c];
            }
        }
        for (int r = 0; r < 4; ++r)
            for (int c = 0; c < 4; ++c) out[r * 4 + c] = a[r][4 + c];
        return true;
    }
};

// Ericson, Real-Time Collision Detection: closest point on triangle to p.
ClosestPoint closest_point_on_triangle(const Vec3& p, const Vec3& a, const Vec3& b, const Vec3& c) {
    const Vec3 ab = b - a;
    const Vec3 ac = c - a;
    const Vec3 ap = p - a;
    const double d1 = dot(ab, ap);
    const double d2 = dot(ac, ap);
    if (d1 <= 0.0 && d2 <= 0.0) return {a, 1.0, 0.0, 0.0};

    const Vec3 bp = p - b;
    const double d3 = dot(ab, bp);
    const double d4 = dot(ac, bp);
    if (d3 >= 0.0 && d4 <= d3) return {b, 0.0, 1.0, 0.0};

    const double vc = d1 * d4 - d3 * d2;
    if (vc <= 0.0 && d1 >= 0.0 && d3 <= 0.0) {
        const double v = d1 / (d1 - d3);
        return {a + ab * v, 1.0 - v, v, 0.0};
    }

    const Vec3 cp = p - c;
    const double d5 = dot(ab, cp);
    const double d6 = dot(ac, cp);
    if (d6 >= 0.0 && d5 <= d6) return {c, 0.0, 0.0, 1.0};

    const double vb = d5 * d2 - d1 * d6;
    if (vb <= 0.0 && d2 >= 0.0 && d6 <= 0.0) {
        const double w = d2 / (d2 - d6);
        return {a + ac * w, 1.0 - w, 0.0, w};
    }

    const double va = d3 * d6 - d5 * d4;
    if (va <= 0.0 && (d4 - d3) >= 0.0 && (d5 - d6) >= 0.0) {
        const double w = (d4 - d3) / ((d4 - d3) + (d5 - d6));
        return {b + (c - b) * w, 0.0, 1.0 - w, w};
    }

    const double denom = 1.0 / (va + vb + vc);
    const double v = vb * denom;
    const double w = vc * denom;
    const double u = 1.0 - v - w;
    return {a * u + b * v + c * w, u, v, w};
}

uint64_t cell_key(int64_t x, int64_t y, int64_t z) {
    return (static_cast<uint64_t>(x) * 73856093ull) ^
           (static_cast<uint64_t>(y) * 19349663ull) ^
           (static_cast<uint64_t>(z) * 83492791ull);
}

double point_aabb_dist2(const Vec3& p, const Vec3& mn, const Vec3& mx) {
    double dx = 0.0, dy = 0.0, dz = 0.0;
    if (p.x < mn.x) dx = mn.x - p.x; else if (p.x > mx.x) dx = p.x - mx.x;
    if (p.y < mn.y) dy = mn.y - p.y; else if (p.y > mx.y) dy = p.y - mx.y;
    if (p.z < mn.z) dz = mn.z - p.z; else if (p.z > mx.z) dz = p.z - mx.z;
    return dx * dx + dy * dy + dz * dz;
}
}  // namespace

Solver::Solver() = default;
Solver::~Solver() = default;

void Solver::set_quality_level(int level) {
    quality_level_ = std::clamp(level, 0, 5);
}

bool Solver::init(const Scene& scene, const SimConfig& config, std::string& error,
                  const std::string& backend) {
    if (scene.rest_positions.size() % 3 != 0 || scene.triangles.size() % 3 != 0) {
        error = "mesh buffers are not multiples of 3";
        return false;
    }
    if (scene.vertex_count() == 0 || scene.triangle_count() == 0) {
        error = "mesh must contain at least one vertex and one triangle";
        return false;
    }
    if (config.substeps < 1 || config.substeps > 64 || config.iterations < 1 ||
        config.iterations > 64 || !(config.dt > 0.0) || config.dt > 0.1) {
        error = "invalid time-step / substeps / iterations";
        return false;
    }
    if (!is_finite(config.gravity) || config.damping < 0.0 || config.damping >= 1.0 ||
        config.material.density <= 0.0 || config.material.friction < 0.0 ||
        config.material.friction > 1.0 || config.material.stretch_compliance < 0.0 ||
        config.material.bend_compliance < 0.0 || config.material.thickness < 0.0) {
        error = "invalid simulation material or damping parameters";
        return false;
    }
    if (config.collision.thickness < 0.0 || config.collision.thickness > 0.1 ||
        config.collision.self_thickness < 0.0 || config.collision.self_thickness > 0.1 ||
        config.collision.iterations < 1 || config.collision.iterations > 16) {
        error = "invalid collision parameters";
        return false;
    }
    scene_ = scene;
    config_ = config;
    initialized_ = true;
    build_constraints();
    build_mesh_accels();
    gpu_.reset();
    gpu_ready_ = false;
    backend_name_ = "cpu";
    backend_note_.clear();
    if (backend == "opencl" || backend == "auto") {
        std::vector<GpuEdgeConstraint> gs, gb;
        gs.reserve(stretch_.size());
        gb.reserve(bend_.size());
        for (size_t ci = 0; ci < stretch_.size(); ++ci) {
            const auto& c = stretch_[ci];
            gs.push_back({c.a, c.b, static_cast<float>(c.rest),
                          static_cast<float>(stretch_compliance_[ci])});
        }
        for (size_t ci = 0; ci < bend_.size(); ++ci) {
            const auto& c = bend_[ci];
            gb.push_back({c.a, c.b, static_cast<float>(c.rest),
                          static_cast<float>(bend_compliance_[ci])});
        }
        std::unique_ptr<GpuBackend> accel;
        // Test-only hook used by the M1 runtime fault-injection regression.
        // It is never enabled by the Blender add-on or normal CLI usage.
        if (const char* sim = std::getenv("CSP_TEST_GPU_SIM"); sim && std::string(sim) == "1") {
            auto test_accel = std::make_unique<FloatCpuGpuBackend>();
            if (const char* spec = std::getenv("CSP_TEST_GPU_FAULT")) {
                test_accel->configure_fault_from_string(spec);
            }
            accel = std::move(test_accel);
        } else {
            accel = std::make_unique<OpenCLAccel>();
        }
        std::string gerr;
        int dev_index = -1;
        if (const char* env = std::getenv("CSP_OPENCL_DEVICE")) {
            dev_index = std::atoi(env);
        }
        if (accel->init(scene.vertex_count(), gs, gb, gerr, dev_index)) {
            backend_note_ = accel->device_name() + " — " + accel->device_info();
            gpu_ = std::move(accel);
            gpu_ready_ = true;
            backend_name_ = "opencl";
        } else {
            backend_note_ = gerr;
        }
    }
    reset();
    return true;
}

bool Solver::init_with_gpu_backend(const Scene& scene, const SimConfig& config,
                                   std::unique_ptr<GpuBackend> backend, std::string& error) {
    if (!init(scene, config, error, "cpu")) return false;
    gpu_.reset();
    gpu_ready_ = false;
    backend_name_ = "cpu";
    backend_note_.clear();
    if (!backend) {
        backend_note_ = "null GPU backend";
        return true;
    }
    std::vector<GpuEdgeConstraint> gs, gb;
    gs.reserve(stretch_.size());
    gb.reserve(bend_.size());
    for (size_t ci = 0; ci < stretch_.size(); ++ci) {
        const auto& c = stretch_[ci];
        gs.push_back({c.a, c.b, static_cast<float>(c.rest),
                      static_cast<float>(stretch_compliance_[ci])});
    }
    for (size_t ci = 0; ci < bend_.size(); ++ci) {
        const auto& c = bend_[ci];
        gb.push_back({c.a, c.b, static_cast<float>(c.rest),
                      static_cast<float>(bend_compliance_[ci])});
    }
    std::string gerr;
    if (backend->init(scene.vertex_count(), gs, gb, gerr, -1)) {
        backend_note_ = backend->device_name() + " — " + backend->device_info();
        backend_name_ = backend->backend_kind();
        gpu_ = std::move(backend);
        gpu_ready_ = true;
    } else {
        backend_note_ = gerr;
    }
    return true;
}

void Solver::TriangleMeshAccel::build(const CollisionObject& obj, const std::vector<Vec3>* previous) {
    verts.clear();
    tris = obj.mesh_triangles;
    verts.reserve(obj.mesh_positions.size() / 3);
    for (size_t i = 0; i + 2 < obj.mesh_positions.size(); i += 3) {
        verts.emplace_back(obj.mesh_positions[i], obj.mesh_positions[i + 1], obj.mesh_positions[i + 2]);
    }
    prev_verts.clear();
    prev_active = false;
    prev_max_disp = 0.0;
    if (previous != nullptr && previous->size() == verts.size()) {
        prev_verts = *previous;
        prev_active = true;
        for (size_t i = 0; i < verts.size(); ++i) {
            prev_max_disp = std::max(prev_max_disp, length(verts[i] - prev_verts[i]));
        }
    }
    nodes.clear();
    order.resize(tris.size() / 3);
    std::iota(order.begin(), order.end(), 0u);
    nodes.reserve(order.size() * 2 + 1);
    if (!order.empty()) build_node(0, static_cast<uint32_t>(order.size()));
}

int Solver::TriangleMeshAccel::build_node(uint32_t start, uint32_t count) {
    const int idx = static_cast<int>(nodes.size());
    nodes.emplace_back();
    Vec3 mn{std::numeric_limits<double>::infinity(), std::numeric_limits<double>::infinity(),
            std::numeric_limits<double>::infinity()};
    Vec3 mx{-mn.x, -mn.y, -mn.z};
    for (uint32_t k = 0; k < count; ++k) {
        const uint32_t t = order[start + k];
        for (int e = 0; e < 3; ++e) {
            const Vec3& p = verts[tris[static_cast<size_t>(t) * 3 + e]];
            mn.x = std::min(mn.x, p.x); mn.y = std::min(mn.y, p.y); mn.z = std::min(mn.z, p.z);
            mx.x = std::max(mx.x, p.x); mx.y = std::max(mx.y, p.y); mx.z = std::max(mx.z, p.z);
        }
    }
    nodes[idx].min = mn;
    nodes[idx].max = mx;
    if (count <= 4) {
        nodes[idx].start = start;
        nodes[idx].count = count;
        return idx;
    }
    const Vec3 ext = mx - mn;
    int axis = 0;
    if (ext.y > ext.x && ext.y >= ext.z) axis = 1;
    else if (ext.z > ext.x && ext.z > ext.y) axis = 2;
    auto centroid = [&](uint32_t t) {
        const Vec3 a = verts[tris[static_cast<size_t>(t) * 3 + 0]];
        const Vec3 b = verts[tris[static_cast<size_t>(t) * 3 + 1]];
        const Vec3 c = verts[tris[static_cast<size_t>(t) * 3 + 2]];
        Vec3 p = (a + b + c) * (1.0 / 3.0);
        return axis == 0 ? p.x : (axis == 1 ? p.y : p.z);
    };
    const uint32_t mid = count / 2;
    std::nth_element(order.begin() + start, order.begin() + start + mid, order.begin() + start + count,
                     [&](uint32_t l, uint32_t r) { return centroid(l) < centroid(r); });
    const int left = build_node(start, mid);
    const int right = build_node(start + mid, count - mid);
    nodes[idx].left = left;
    nodes[idx].right = right;
    return idx;
}

void Solver::TriangleMeshAccel::query_point(const Vec3& p, double radius, std::vector<uint32_t>& out) const {
    if (nodes.empty()) return;
    const double r2 = radius * radius + 1e-18;
    // Fixed traversal stack: avoids one heap allocation per vertex query
    // (hundreds of thousands of queries per frame on large stitched garments).
    int stack[256];
    int sp = 0;
    stack[sp++] = 0;
    while (sp > 0) {
        const int ni = stack[--sp];
        const Node& nd = nodes[static_cast<size_t>(ni)];
        if (point_aabb_dist2(p, nd.min, nd.max) > r2) continue;
        if (nd.count > 0) {
            for (uint32_t k = 0; k < nd.count; ++k) out.push_back(order[nd.start + k]);
        } else {
            if (nd.left >= 0 && sp < 256) stack[sp++] = nd.left;
            if (nd.right >= 0 && sp < 256) stack[sp++] = nd.right;
        }
    }
}

double Solver::TriangleMeshAccel::query_closest(const Vec3& p, uint32_t& out_tri,
                                                ClosestPoint& out_cp) const {
    out_tri = UINT32_MAX;
    if (nodes.empty() || tris.empty()) return std::numeric_limits<double>::infinity();
    struct StackItem {
        int node;
        double d2;
    };
    StackItem stack[256];
    int sp = 0;
    const double root_d2 = point_aabb_dist2(p, nodes[0].min, nodes[0].max);
    stack[sp++] = StackItem{0, root_d2};
    double best_d2 = std::numeric_limits<double>::infinity();
    while (sp > 0) {
        const StackItem item = stack[--sp];
        if (item.d2 > best_d2) continue;
        const Node& nd = nodes[static_cast<size_t>(item.node)];
        if (nd.count > 0) {
            for (uint32_t k = 0; k < nd.count; ++k) {
                const uint32_t t = order[nd.start + k];
                const uint32_t ia = tris[static_cast<size_t>(t) * 3 + 0];
                const uint32_t ib = tris[static_cast<size_t>(t) * 3 + 1];
                const uint32_t ic = tris[static_cast<size_t>(t) * 3 + 2];
                if (ia >= verts.size() || ib >= verts.size() || ic >= verts.size()) continue;
                const ClosestPoint cp = closest_point_on_triangle(p, verts[ia], verts[ib], verts[ic]);
                const Vec3 d = p - cp.q;
                const double d2 = dot(d, d);
                if (d2 < best_d2) {
                    best_d2 = d2;
                    out_tri = t;
                    out_cp = cp;
                }
            }
        } else {
            // Push farther child first so the nearer child is popped next (DFS best-first).
            int l = nd.left;
            int r = nd.right;
            double dl = l >= 0 ? point_aabb_dist2(p, nodes[static_cast<size_t>(l)].min, nodes[static_cast<size_t>(l)].max)
                               : std::numeric_limits<double>::infinity();
            double dr = r >= 0 ? point_aabb_dist2(p, nodes[static_cast<size_t>(r)].min, nodes[static_cast<size_t>(r)].max)
                               : std::numeric_limits<double>::infinity();
            if (dl > dr) { std::swap(l, r); std::swap(dl, dr); }
            if (r >= 0 && dr <= best_d2 && sp < 256) stack[sp++] = StackItem{r, dr};
            if (l >= 0 && dl <= best_d2 && sp < 256) stack[sp++] = StackItem{l, dl};
        }
    }
    (void)out_cp;
    return best_d2;
}

void Solver::TriangleMeshAccel::query_segment(const Vec3& p0, const Vec3& p1, double radius,
                                               std::vector<uint32_t>& out) const {
    if (nodes.empty()) return;
    const double pad = radius + 1e-9;
    const Vec3 mn{std::min(p0.x, p1.x) - pad, std::min(p0.y, p1.y) - pad, std::min(p0.z, p1.z) - pad};
    const Vec3 mx{std::max(p0.x, p1.x) + pad, std::max(p0.y, p1.y) + pad, std::max(p0.z, p1.z) + pad};
    int stack[256];
    int sp = 0;
    stack[sp++] = 0;
    while (sp > 0) {
        const int ni = stack[--sp];
        const Node& nd = nodes[static_cast<size_t>(ni)];
        if (nd.max.x < mn.x || nd.min.x > mx.x || nd.max.y < mn.y || nd.min.y > mx.y ||
            nd.max.z < mn.z || nd.min.z > mx.z) continue;
        if (nd.count > 0) {
            for (uint32_t k = 0; k < nd.count; ++k) out.push_back(order[nd.start + k]);
        } else {
            if (nd.left >= 0 && sp < 256) stack[sp++] = nd.left;
            if (nd.right >= 0 && sp < 256) stack[sp++] = nd.right;
        }
    }
}

void Solver::build_mesh_accels() {
    mesh_accels_.clear();
    collision_accel_.assign(scene_.collisions.size(), -1);
    for (size_t i = 0; i < scene_.collisions.size(); ++i) {
        const auto& obj = scene_.collisions[i];
        if (obj.type != CollisionObject::Type::Mesh) continue;
        TriangleMeshAccel accel;
        accel.build(obj);
        collision_accel_[i] = static_cast<int>(mesh_accels_.size());
        mesh_accels_.push_back(std::move(accel));
    }
}

bool Solver::update_mesh_collider(const std::string& id, const std::vector<float>& positions,
                                  const std::vector<uint32_t>& triangles, std::string& error) {
    if (positions.empty() || positions.size() % 3 != 0) {
        error = "mesh collider positions must be non-empty float32[3*N]";
        return false;
    }
    if (triangles.empty() || triangles.size() % 3 != 0) {
        error = "mesh collider triangles must be non-empty uint32[3*M]";
        return false;
    }
    const size_t vn = positions.size() / 3;
    for (size_t i = 0; i < positions.size(); ++i) {
        if (!std::isfinite(positions[i])) {
            error = "mesh collider contains NaN/Inf vertex";
            return false;
        }
    }
    for (size_t t = 0; t < triangles.size(); t += 3) {
        if (triangles[t] >= vn || triangles[t + 1] >= vn || triangles[t + 2] >= vn ||
            triangles[t] == triangles[t + 1] || triangles[t + 1] == triangles[t + 2] ||
            triangles[t] == triangles[t + 2]) {
            error = "mesh collider contains invalid triangle index";
            return false;
        }
    }
    for (size_t i = 0; i < scene_.collisions.size(); ++i) {
        auto& obj = scene_.collisions[i];
        if (obj.type != CollisionObject::Type::Mesh || obj.id != id) continue;
        obj.mesh_positions = positions;
        obj.mesh_triangles = triangles;
        const int ai = collision_accel_[i];
        if (ai >= 0 && static_cast<size_t>(ai) < mesh_accels_.size()) {
            TriangleMeshAccel accel;
            accel.build(obj, &mesh_accels_[static_cast<size_t>(ai)].verts);
            mesh_accels_[static_cast<size_t>(ai)] = std::move(accel);
        } else {
            TriangleMeshAccel accel;
            accel.build(obj);
            collision_accel_[i] = static_cast<int>(mesh_accels_.size());
            mesh_accels_.push_back(std::move(accel));
        }
        return true;
    }
    error = "mesh collider not found: " + id;
    return false;
}

bool Solver::update_mesh_collider_transform(const std::string& id, const double* matrix16,
                                             std::string& error) {
    for (size_t i = 0; i < scene_.collisions.size(); ++i) {
        if (scene_.collisions[i].type != CollisionObject::Type::Mesh || scene_.collisions[i].id != id) continue;
        if (!matrix16) {
            error = "missing collider transform matrix";
            return false;
        }
        for (int k = 0; k < 16; ++k) {
            if (!std::isfinite(matrix16[k])) {
                error = "mesh collider transform contains NaN/Inf";
                return false;
            }
        }
        const int ai = collision_accel_[i];
        if (ai < 0 || static_cast<size_t>(ai) >= mesh_accels_.size()) {
            error = "mesh collider acceleration not found: " + id;
            return false;
        }
        Affine4 pose;
        for (int k = 0; k < 16; ++k) pose.m[k] = matrix16[k];
        Affine4 inv;
        if (!AffineOps::invert(pose.m, inv.m)) {
            error = "mesh collider transform is singular";
            return false;
        }
        auto& accel = mesh_accels_[static_cast<size_t>(ai)];
        // If several transform updates arrive before the next physics step, keep the
        // original previous pose so the swept query covers the whole displacement.
        if (!accel.prev_active) {
            accel.prev_pose = accel.pose;
            accel.inv_prev_pose = accel.inv_pose;
            accel.prev_pose_active = true;
        }
        accel.prev_active = true;
        accel.pose = pose;
        accel.inv_pose = inv;
        double max_disp = accel.prev_max_disp;
        const size_t step = std::max<size_t>(1, accel.verts.size() / 256);
        for (size_t v = 0; v < accel.verts.size(); v += step) {
            const Vec3 before = AffineOps::point(accel.prev_pose.m, accel.verts[v]);
            const Vec3 after = AffineOps::point(accel.pose.m, accel.verts[v]);
            max_disp = std::max(max_disp, length(after - before));
        }
        accel.prev_max_disp = max_disp;
        return true;
    }
    error = "mesh collider not found: " + id;
    return false;
}

void Solver::set_grab(const std::vector<uint32_t>& indices, const std::vector<Vec3>& offsets, const Vec3& target) {
    const uint32_t n = scene_.vertex_count();
    const bool was_active = grab_.active;
    grabbed_.assign(n, 0);
    grab_offset_by_vertex_.assign(n, Vec3{});
    grab_.indices.clear();
    grab_.offsets.clear();
    grab_.active = false;
    for (size_t k = 0; k < indices.size(); ++k) {
        const uint32_t idx = indices[k];
        if (idx >= n || grabbed_[idx]) continue;
        const Vec3 off = k < offsets.size() ? offsets[k] : Vec3{};
        grabbed_[idx] = 1;
        grab_offset_by_vertex_[idx] = off;
        grab_.indices.push_back(idx);
        grab_.offsets.push_back(off);
    }
    if (grab_.indices.empty()) return;
    grab_.active = true;
    grab_.target = target;
    if (!was_active) {
        grab_has_step_target_ = false;
        grab_.velocity = Vec3{};
    }
}

void Solver::clear_grab() {
    grab_.active = false;
    grab_.indices.clear();
    grab_.offsets.clear();
    grab_.velocity = Vec3{};
    grab_has_step_target_ = false;
    grabbed_.assign(scene_.vertex_count(), 0);
    grab_offset_by_vertex_.assign(scene_.vertex_count(), Vec3{});
}


void Solver::build_constraints() {
    const uint32_t n = scene_.vertex_count();
    const uint32_t m = scene_.triangle_count();
    stretch_.clear();
    bend_.clear();
    stretch_compliance_.clear();
    bend_compliance_.clear();
    vertex_adj_.assign(n, {});
    double edge_sum = 0.0;
    std::unordered_map<uint64_t, std::pair<uint32_t, uint32_t>> edge_opposite;
    edge_opposite.reserve(static_cast<size_t>(m) * 2);
    std::vector<uint8_t> edge_used(static_cast<size_t>(m) * 3 + 3, 0);
    std::unordered_map<uint64_t, uint32_t> edge_id;
    edge_id.reserve(static_cast<size_t>(m) * 2);

    auto rest_pos = [&](uint32_t i) -> Vec3 {
        const float* p = &scene_.rest_positions[static_cast<size_t>(i) * 3];
        return {p[0], p[1], p[2]};
    };
    // Anisotropic stretch prototype: blend warp/weft compliance by the angle
    // between the rest edge direction and the material warp axis.
    const Vec3 warp_axis = config_.material.anisotropic
        ? config_.material.warp_dir * (1.0 / std::max(1e-12, length(config_.material.warp_dir)))
        : Vec3{1.0, 0.0, 0.0};
    auto stretch_compliance_for = [&](const Vec3& edge_vec) -> double {
        if (!config_.material.anisotropic) return config_.material.stretch_compliance;
        const double el = length(edge_vec);
        if (el < 1e-12) return 0.5 * (config_.material.warp_compliance + config_.material.weft_compliance);
        const double c = std::clamp(std::fabs(dot(edge_vec * (1.0 / el), warp_axis)), 0.0, 1.0);
        const double c2 = c * c;
        return config_.material.warp_compliance * c2 + config_.material.weft_compliance * (1.0 - c2);
    };

    for (uint32_t t = 0; t < m; ++t) {
        const uint32_t i0 = scene_.triangles[static_cast<size_t>(t) * 3 + 0];
        const uint32_t i1 = scene_.triangles[static_cast<size_t>(t) * 3 + 1];
        const uint32_t i2 = scene_.triangles[static_cast<size_t>(t) * 3 + 2];
        const uint32_t tri[3] = {i0, i1, i2};
        for (int e = 0; e < 3; ++e) {
            const uint32_t u = tri[e];
            const uint32_t v = tri[(e + 1) % 3];
            const uint32_t opp = tri[(e + 2) % 3];
            const uint64_t key = edge_key(u, v);
            auto it = edge_id.find(key);
            if (it == edge_id.end()) {
                const uint32_t id = static_cast<uint32_t>(stretch_.size());
                edge_id.emplace(key, id);
                Vec3 ru = rest_pos(u);
                Vec3 rv = rest_pos(v);
                const double rest_len = length(ru - rv);
                stretch_.push_back({std::min(u, v), std::max(u, v), rest_len});
                stretch_compliance_.push_back(stretch_compliance_for(rv - ru));
                edge_sum += rest_len;
                edge_opposite.emplace(key, std::make_pair(opp, 0xFFFFFFFFu));
            } else {
                auto& rec = edge_opposite[key];
                if (rec.second == 0xFFFFFFFFu && rec.first != opp) {
                    rec.second = opp;
                    Vec3 ra = rest_pos(rec.first);
                    Vec3 rb = rest_pos(opp);
                    bend_.push_back({std::min(rec.first, opp), std::max(rec.first, opp),
                                     length(ra - rb)});
                    bend_compliance_.push_back(config_.material.bend_compliance);
                }
            }
        }
    }

    // Seam constraints: zero-rest-length distance constraints between paired stitch
    // vertices. They reuse the XPBD stretch solver (and the OpenCL distance kernel),
    // so sewing works identically on CPU and GPU. Appended after computing the
    // regular edge-length average so tiny/zero seam rest lengths don't skew the
    // self-collision cell size.
    avg_edge_ = stretch_.empty() ? 0.05 : edge_sum / static_cast<double>(stretch_.size());
    edge_constraint_count_ = stretch_.size();
    seam_constraint_begin_ = stretch_.size();
    for (const auto& seam : scene_.seams) {
        if (seam.a >= n || seam.b >= n || seam.a == seam.b) continue;
        stretch_.push_back({std::min(seam.a, seam.b), std::max(seam.a, seam.b), 0.0});
        stretch_compliance_.push_back(seam.compliance);
    }
    seam_constraint_count_ = stretch_.size() - seam_constraint_begin_;

    // Shear constraints: rest-length distance constraints across quad diagonals
    // (generated by the Blender add-on from quad faces). Like seams they reuse the
    // XPBD/OpenCL stretch distance kernel, but keep their rest length > 0.
    shear_constraint_begin_ = stretch_.size();
    for (const auto& sh : scene_.shears) {
        if (sh.a >= n || sh.b >= n || sh.a == sh.b || !(sh.rest > 1e-9) || !std::isfinite(sh.rest)) continue;
        stretch_.push_back({std::min(sh.a, sh.b), std::max(sh.a, sh.b), sh.rest});
        stretch_compliance_.push_back(sh.compliance);
    }
    shear_constraint_count_ = stretch_.size() - shear_constraint_begin_;

    stretch_inv_rest_.resize(stretch_.size());
    for (size_t ci = 0; ci < stretch_.size(); ++ci) {
        const double rest = stretch_[ci].rest;
        stretch_inv_rest_[ci] = rest > 1e-12 ? 1.0 / rest : 0.0;
    }
    for (const auto& c : stretch_) {
        vertex_adj_[c.a].push_back(c.b);
        vertex_adj_[c.b].push_back(c.a);
    }
    for (auto& adj : vertex_adj_) {
        std::sort(adj.begin(), adj.end());
        adj.erase(std::unique(adj.begin(), adj.end()), adj.end());
    }

    // Vertex masses from triangle areas (lumped mass).
    std::vector<double> mass(n, 0.0);
    const double density = config_.material.density;
    for (uint32_t t = 0; t < m; ++t) {
        const uint32_t i0 = scene_.triangles[static_cast<size_t>(t) * 3 + 0];
        const uint32_t i1 = scene_.triangles[static_cast<size_t>(t) * 3 + 1];
        const uint32_t i2 = scene_.triangles[static_cast<size_t>(t) * 3 + 2];
        Vec3 a = rest_pos(i0), b = rest_pos(i1), c = rest_pos(i2);
        double area = 0.5 * length(cross(b - a, c - a));
        if (!std::isfinite(area) || area < 0.0) area = 0.0;
        const double share = density * area / 3.0;
        mass[i0] += share;
        mass[i1] += share;
        mass[i2] += share;
    }

    pin_targets_.assign(n, Vec3{});
    pinned_.assign(n, 0);
    for (uint32_t i = 0; i < n; ++i) {
        pin_targets_[i] = rest_pos(i);
    }
    for (const auto& pin : scene_.pins) {
        for (uint32_t idx : pin.indices) {
            if (idx >= n) continue;
            pinned_[idx] = 1;
            if (pin.has_target && pin.indices.size() == 1) {
                pin_targets_[idx] = pin.target;
            }
        }
    }
    pinned_indices_.clear();
    for (uint32_t i = 0; i < n; ++i) {
        if (pinned_[i]) pinned_indices_.push_back(i);
    }
    inv_mass_.assign(n, 0.0);
    for (uint32_t i = 0; i < n; ++i) {
        if (pinned_[i]) {
            inv_mass_[i] = 0.0;
        } else {
            double mi = std::max(mass[i], 1e-8);
            inv_mass_[i] = 1.0 / mi;
        }
    }

    lambda_stretch_.assign(stretch_.size(), 0.0);
    lambda_bend_.assign(bend_.size(), 0.0);
    constraint_cache_h_ = -1.0;
    contact_normal_.assign(n, Vec3{});
    contact_flag_.assign(n, 0);
    grabbed_.assign(n, 0);
    self_seen_.assign(static_cast<size_t>(m), 0);
    self_seen_gen_ = 0;
    self_cell_ = std::max(config_.collision.self_thickness * 2.0, avg_edge_);
    if (!(self_cell_ > 1e-6)) self_cell_ = 0.01;
    pos_.assign(n, Vec3{});
    prev_.assign(n, Vec3{});
    vel_.assign(n, Vec3{});
    frame_positions_.assign(static_cast<size_t>(n) * 3, 0.0f);
}

void Solver::reset() {
    const uint32_t n = scene_.vertex_count();
    for (uint32_t i = 0; i < n; ++i) {
        const float* p = &scene_.rest_positions[static_cast<size_t>(i) * 3];
        pos_[i] = {p[0], p[1], p[2]};
        prev_[i] = pos_[i];
        vel_[i] = {0, 0, 0};
    }
    // Pinned vertices start at their target (same as rest for normal scenes).
    for (uint32_t i = 0; i < n; ++i) {
        if (pinned_[i]) {
            pos_[i] = pin_targets_[i];
            prev_[i] = pos_[i];
        }
    }
    std::fill(lambda_stretch_.begin(), lambda_stretch_.end(), 0.0);
    std::fill(lambda_bend_.begin(), lambda_bend_.end(), 0.0);
    std::fill(contact_flag_.begin(), contact_flag_.end(), 0);
    clear_grab();
    frame_index_ = 0;
    sim_time_ = 0.0;
    stats_ = StepStats{};
    rebuild_f32();
}

void Solver::prepare_constraint_cache() {
    if (constraint_cache_h_ == current_h_ &&
        stretch_alpha_.size() == stretch_.size() &&
        bend_alpha_.size() == bend_.size()) {
        return;
    }
    const double h2 = current_h_ * current_h_;
    stretch_alpha_.resize(stretch_.size());
    stretch_inv_denom_.resize(stretch_.size());
    for (size_t ci = 0; ci < stretch_.size(); ++ci) {
        const auto& c = stretch_[ci];
        const double alpha = stretch_compliance_[ci] / h2;
        stretch_alpha_[ci] = alpha;
        const double wsum = inv_mass_[c.a] + inv_mass_[c.b];
        stretch_inv_denom_[ci] = wsum > 0.0 ? 1.0 / (wsum + alpha) : 0.0;
    }
    bend_alpha_.resize(bend_.size());
    bend_inv_denom_.resize(bend_.size());
    for (size_t ci = 0; ci < bend_.size(); ++ci) {
        const auto& c = bend_[ci];
        const double alpha = bend_compliance_[ci] / h2;
        bend_alpha_[ci] = alpha;
        const double wsum = inv_mass_[c.a] + inv_mass_[c.b];
        bend_inv_denom_[ci] = wsum > 0.0 ? 1.0 / (wsum + alpha) : 0.0;
    }
    constraint_cache_h_ = current_h_;
}

template <bool First, bool Final>
void Solver::solve_stretch() {
    const size_t count = stretch_.size();
    for (size_t ci = 0; ci < count; ++ci) {
        const auto& c = stretch_[ci];
        const double inv_denom = stretch_inv_denom_[ci];
        if (inv_denom == 0.0) continue;
        const double w0 = inv_mass_[c.a];
        const double w1 = inv_mass_[c.b];
        // Load endpoints once; a != b is guaranteed by construction. Keeping
        // both snapshots in registers avoids reloading pos_[a]/pos_[b] after
        // the lambda update and makes the two endpoint stores independent.
        const Vec3 pa = pos_[c.a];
        const Vec3 pb = pos_[c.b];
        Vec3 d = pb - pa;
        const double len = length(d);
        if (len < 1e-12) continue;
        const Vec3 n = d * (1.0 / len);
        const double C = len - c.rest;
        const double alpha = stretch_alpha_[ci];
        // Each substep logically resets lambda to zero. The first iteration
        // therefore uses zero without reading the array (and without a full
        // 7 MB memset per substep); only subsequent iterations read/write it.
        const double lambda_old = First ? 0.0 : lambda_stretch_[ci];
        const double dl = (-C - alpha * lambda_old) * inv_denom;
        if (!Final) lambda_stretch_[ci] = First ? dl : (lambda_old + dl);
        pos_[c.a] = pa - n * (w0 * dl);
        pos_[c.b] = pb + n * (w1 * dl);
    }
}

template <bool First, bool Final>
void Solver::solve_bend() {
    const size_t count = bend_.size();
    for (size_t ci = 0; ci < count; ++ci) {
        const auto& c = bend_[ci];
        const double inv_denom = bend_inv_denom_[ci];
        if (inv_denom == 0.0) continue;
        const double w0 = inv_mass_[c.a];
        const double w1 = inv_mass_[c.b];
        const Vec3 pa = pos_[c.a];
        const Vec3 pb = pos_[c.b];
        Vec3 d = pb - pa;
        const double len = length(d);
        if (len < 1e-12) continue;
        const Vec3 n = d * (1.0 / len);
        const double C = len - c.rest;
        const double alpha = bend_alpha_[ci];
        const double lambda_old = First ? 0.0 : lambda_bend_[ci];
        const double dl = (-C - alpha * lambda_old) * inv_denom;
        if (!Final) lambda_bend_[ci] = First ? dl : (lambda_old + dl);
        pos_[c.a] = pa - n * (w0 * dl);
        pos_[c.b] = pb + n * (w1 * dl);
    }
}

void Solver::solve_colliders(bool sweep) {
    const double thickness = config_.collision.thickness;
    const uint32_t n = scene_.vertex_count();
    auto& candidates = collider_candidates_;
    const uint32_t col_stride = static_cast<uint32_t>(std::max(1, slice_stride_));
    const uint32_t col_begin = n > 0 ? std::min<uint32_t>(slice_offset_, n - 1) : 0;
    for (uint32_t i = col_begin; i < n; i += col_stride) {
        if (inv_mass_[i] <= 0.0) continue;
        for (size_t ci = 0; ci < scene_.collisions.size(); ++ci) {
            const auto& obj = scene_.collisions[ci];
            if (obj.type == CollisionObject::Type::Plane) {
                const double d = dot(pos_[i] - obj.point, obj.normal);
                if (d < thickness) {
                    stats_.collision_max_depth = std::max(stats_.collision_max_depth, thickness - d);
                    pos_[i] += obj.normal * (thickness - d);
                    contact_normal_[i] = obj.normal;
                    if (!contact_flag_[i]) {
                        contact_flag_[i] = 1;
                        stats_.collisions += 1;
                    }
                }
            } else if (obj.type == CollisionObject::Type::Sphere) {
                Vec3 off = pos_[i] - obj.center;
                double len = length(off);
                const double min_dist = obj.radius + thickness;
                if (len < min_dist) {
                    stats_.collision_max_depth = std::max(stats_.collision_max_depth, min_dist - len);
                    Vec3 n = (len > 1e-9) ? off * (1.0 / len) : Vec3{0, 1, 0};
                    pos_[i] = obj.center + n * min_dist;
                    contact_normal_[i] = n;
                    if (!contact_flag_[i]) {
                        contact_flag_[i] = 1;
                        stats_.collisions += 1;
                    }
                }
            } else if (obj.type == CollisionObject::Type::Mesh) {
                const int ai = collision_accel_[ci];
                if (ai < 0) continue;
                const auto& accel = mesh_accels_[static_cast<size_t>(ai)];
                if (accel.tris.size() < 3) continue;
                candidates.clear();
                const Vec3 pl = AffineOps::point(accel.inv_pose.m, pos_[i]);
                const Vec3 prev_local_cur = AffineOps::point(accel.inv_pose.m, prev_[i]);
                const double moved = length(pl - prev_local_cur);
                const double query_pad = thickness + (accel.prev_active ? accel.prev_max_disp : 0.0);
                // Resolve one triangle against the cloth point. kUseCp lets the nearest-point
                // fast path reuse the ClosestPoint already computed during BVH traversal.
                auto resolve_triangle = [&](uint32_t t, const ClosestPoint* cp_in) {
                    const uint32_t ia = accel.tris[static_cast<size_t>(t) * 3 + 0];
                    const uint32_t ib = accel.tris[static_cast<size_t>(t) * 3 + 1];
                    const uint32_t ic = accel.tris[static_cast<size_t>(t) * 3 + 2];
                    if (ia >= accel.verts.size() || ib >= accel.verts.size() || ic >= accel.verts.size()) return;
                    const Vec3& a = accel.verts[ia];
                    const Vec3& b = accel.verts[ib];
                    const Vec3& c = accel.verts[ic];
                    const Vec3 tri_n = cross(b - a, c - a);
                    const double tri_area2 = length(tri_n);
                    if (tri_area2 < 1e-14) return;
                    const ClosestPoint cp = cp_in ? *cp_in : closest_point_on_triangle(pl, a, b, c);
                    const Vec3 tri_n_unit = tri_n * (1.0 / tri_area2);
                    const bool inside = cp.u > 1e-9 && cp.v > 1e-9 && cp.w > 1e-9;
                    // Contact side comes from the cloth position relative to the collider's
                    // previous pose/geometry, so moving colliders push cloth correctly even
                    // when they move farther than the collision thickness in one tick.
                    Vec3 prev_local = prev_local_cur;
                    if (accel.prev_pose_active) {
                        prev_local = AffineOps::point(accel.inv_prev_pose.m, prev_[i]);
                    }
                    Vec3 prev_cp_q = cp.q;
                    if (accel.prev_active) {
                        const auto& pv = (accel.prev_verts.size() == accel.verts.size()) ? accel.prev_verts : accel.verts;
                        const ClosestPoint pcp = closest_point_on_triangle(prev_local, pv[ia], pv[ib], pv[ic]);
                        prev_cp_q = pcp.q;
                    } else {
                        const ClosestPoint pcp = closest_point_on_triangle(prev_local, a, b, c);
                        prev_cp_q = pcp.q;
                    }
                    const Vec3 side_vec = prev_local - prev_cp_q;
                    Vec3 n;
                    if (inside || length(side_vec) < 1e-9) {
                        n = dot(side_vec, tri_n_unit) >= 0.0 ? tri_n_unit : tri_n_unit * -1.0;
                    } else {
                        const double sl = length(side_vec);
                        n = side_vec * (1.0 / sl);
                    }
                    const double sd = dot(pl - cp.q, n);
                    if (sd >= thickness) return;
                    stats_.collision_max_depth = std::max(stats_.collision_max_depth, thickness - sd);
                    const Vec3 pl_new = cp.q + n * thickness;
                    pos_[i] = AffineOps::point(accel.pose.m, pl_new);
                    contact_normal_[i] = AffineOps::normal_from_inv(accel.inv_pose.m, n);
                    if (!contact_flag_[i]) {
                        contact_flag_[i] = 1;
                        stats_.collisions += 1;
                    }
                };
                if (sweep && moved > thickness * 0.5) {
                    accel.query_segment(prev_local_cur, pl, query_pad, candidates);
                    for (uint32_t t : candidates) resolve_triangle(t, nullptr);
                } else if (sweep && query_pad > thickness) {
                    accel.query_segment(pl, pl, query_pad, candidates);
                    for (uint32_t t : candidates) resolve_triangle(t, nullptr);
                } else {
                    // Static / near-static collider: only the nearest surface triangle can
                    // produce a contact for this cloth point. Best-first BVH finds it in
                    // O(log T) node visits instead of enumerating all triangles inside
                    // the thickness sphere (huge savings with thickness=0.1 over dense meshes).
                    uint32_t t = UINT32_MAX;
                    ClosestPoint cp{};
                    const double d2 = accel.query_closest(pl, t, cp);
                    if (t != UINT32_MAX && d2 <= thickness * thickness + 1e-18) {
                        resolve_triangle(t, &cp);
                    }
                }
            }
        }
    }
}

bool Solver::is_self_adjacent(uint32_t v, uint32_t a, uint32_t b, uint32_t c) const {
    if (v == a || v == b || v == c) return true;
    if (v >= vertex_adj_.size()) return false;
    const auto& adj = vertex_adj_[v];
    auto has = [&](uint32_t x) { return std::binary_search(adj.begin(), adj.end(), x); };
    return has(a) || has(b) || has(c);
}

void Solver::rebuild_self_grid() {
    self_grid_head_.clear();
    self_grid_cell_keys_.clear();
    self_grid_cell_offsets_.clear();
    self_grid_cell_tris_.clear();
    self_tri_ranges_.clear();
    const double th = config_.collision.self_thickness;
    const double cell = self_cell_;
    const uint32_t m = scene_.triangle_count();
    self_tri_min_.assign(m, Vec3{});
    self_tri_max_.assign(m, Vec3{});
    if (!(cell > 1e-9)) return;
    const uint32_t n = scene_.vertex_count();
    self_tri_ranges_.reserve(m);
    size_t total_entries = 0;
    for (uint32_t t = 0; t < m; ++t) {
        const uint32_t i0 = scene_.triangles[static_cast<size_t>(t) * 3 + 0];
        const uint32_t i1 = scene_.triangles[static_cast<size_t>(t) * 3 + 1];
        const uint32_t i2 = scene_.triangles[static_cast<size_t>(t) * 3 + 2];
        if (i0 >= n || i1 >= n || i2 >= n) continue;
        const Vec3& a = pos_[i0];
        const Vec3& b = pos_[i1];
        const Vec3& c = pos_[i2];
        const double pad = th + 1e-9;
        const Vec3 tmin{std::min({a.x, b.x, c.x}), std::min({a.y, b.y, c.y}), std::min({a.z, b.z, c.z})};
        const Vec3 tmax{std::max({a.x, b.x, c.x}), std::max({a.y, b.y, c.y}), std::max({a.z, b.z, c.z})};
        self_tri_min_[t] = tmin;
        self_tri_max_[t] = tmax;
        SelfTriRange rg;
        rg.tri = t;
        rg.x0 = static_cast<int64_t>(std::floor((tmin.x - pad) / cell));
        rg.x1 = static_cast<int64_t>(std::floor((tmax.x + pad) / cell));
        rg.y0 = static_cast<int64_t>(std::floor((tmin.y - pad) / cell));
        rg.y1 = static_cast<int64_t>(std::floor((tmax.y + pad) / cell));
        rg.z0 = static_cast<int64_t>(std::floor((tmin.z - pad) / cell));
        rg.z1 = static_cast<int64_t>(std::floor((tmax.z + pad) / cell));
        const int64_t span_x = std::min<int64_t>(rg.x1 - rg.x0 + 1, 1000);
        const int64_t span_y = std::min<int64_t>(rg.y1 - rg.y0 + 1, 1000);
        const int64_t span_z = std::min<int64_t>(rg.z1 - rg.z0 + 1, 1000);
        if (span_x <= 0 || span_y <= 0 || span_z <= 0) continue;
        // A degenerate/huge triangle only goes into its centroid cell; ordinary
        // cloth triangles span a handful of cells.
        if (span_x * span_y * span_z > 512) {
            Vec3 cen = (a + b + c) * (1.0 / 3.0);
            rg.x0 = rg.x1 = static_cast<int64_t>(std::floor(cen.x / cell));
            rg.y0 = rg.y1 = static_cast<int64_t>(std::floor(cen.y / cell));
            rg.z0 = rg.z1 = static_cast<int64_t>(std::floor(cen.z / cell));
            rg.centroid = true;
            total_entries += 1;
            self_tri_ranges_.push_back(rg);
            continue;
        }
        total_entries += static_cast<size_t>(span_x * span_y * span_z);
        self_tri_ranges_.push_back(rg);
    }
    if (total_entries == 0) return;
    // Open addressing with load factor <= 0.5; cap growth for pathological meshes.
    size_t cap = 1024;
    const size_t want = total_entries * 2 + 16;
    while (cap < want && cap < (size_t{1} << 26)) cap <<= 1;
    self_grid_head_.assign(cap, -1);
    const size_t mask = cap - 1;
    std::vector<int32_t> cell_counts;
    cell_counts.reserve(std::min<size_t>(total_entries, 4096));
    self_grid_cell_keys_.reserve(std::min<size_t>(total_entries, 4096));
    auto find_or_add_cell = [&](uint64_t key) -> int32_t {
        uint64_t mixed = key * 0x9E3779B97F4A7C15ull;
        mixed ^= mixed >> 32;
        size_t h = static_cast<size_t>(mixed) & mask;
        for (;;) {
            const int32_t cid = self_grid_head_[h];
            if (cid < 0) {
                const int32_t new_id = static_cast<int32_t>(self_grid_cell_keys_.size());
                self_grid_cell_keys_.push_back(key);
                cell_counts.push_back(0);
                self_grid_head_[h] = new_id;
                return new_id;
            }
            if (self_grid_cell_keys_[static_cast<size_t>(cid)] == key) return cid;
            h = (h + 1) & mask;
        }
    };
    for (const auto& rg : self_tri_ranges_) {
        if (rg.centroid) {
            const int32_t cid = find_or_add_cell(cell_key(rg.x0, rg.y0, rg.z0));
            ++cell_counts[static_cast<size_t>(cid)];
            continue;
        }
        for (int64_t ix = rg.x0; ix <= rg.x1; ++ix) {
            for (int64_t iy = rg.y0; iy <= rg.y1; ++iy) {
                for (int64_t iz = rg.z0; iz <= rg.z1; ++iz) {
                    const int32_t cid = find_or_add_cell(cell_key(ix, iy, iz));
                    ++cell_counts[static_cast<size_t>(cid)];
                }
            }
        }
    }
    const size_t cell_count = cell_counts.size();
    self_grid_cell_offsets_.assign(cell_count + 1, 0);
    for (size_t c = 0; c < cell_count; ++c) {
        self_grid_cell_offsets_[c + 1] = self_grid_cell_offsets_[c] + static_cast<uint32_t>(cell_counts[c]);
    }
    self_grid_cell_tris_.resize(self_grid_cell_offsets_[cell_count]);
    std::vector<uint32_t> cursor(self_grid_cell_offsets_.begin(), self_grid_cell_offsets_.end() - 1);
    auto lookup_cell = [&](uint64_t key) -> int32_t {
        uint64_t mixed = key * 0x9E3779B97F4A7C15ull;
        mixed ^= mixed >> 32;
        size_t h = static_cast<size_t>(mixed) & mask;
        for (;;) {
            const int32_t cid = self_grid_head_[h];
            if (cid < 0) return -1;
            if (self_grid_cell_keys_[static_cast<size_t>(cid)] == key) return cid;
            h = (h + 1) & mask;
        }
    };
    for (const auto& rg : self_tri_ranges_) {
        if (rg.centroid) {
            const int32_t cid = lookup_cell(cell_key(rg.x0, rg.y0, rg.z0));
            if (cid >= 0) {
                self_grid_cell_tris_[cursor[static_cast<size_t>(cid)]++] = rg.tri;
            }
            continue;
        }
        for (int64_t ix = rg.x0; ix <= rg.x1; ++ix) {
            for (int64_t iy = rg.y0; iy <= rg.y1; ++iy) {
                for (int64_t iz = rg.z0; iz <= rg.z1; ++iz) {
                    const int32_t cid = lookup_cell(cell_key(ix, iy, iz));
                    if (cid >= 0) {
                        self_grid_cell_tris_[cursor[static_cast<size_t>(cid)]++] = rg.tri;
                    }
                }
            }
        }
    }
}

void Solver::solve_self_collisions() {
    if (!config_.collision.self_collision) return;
    const double thickness = config_.collision.self_thickness;
    if (thickness <= 0.0) return;
    const uint32_t n = scene_.vertex_count();
    const uint32_t m = scene_.triangle_count();
    if (n < 4 || m < 2) return;
    rebuild_self_grid();
    if (self_grid_cell_tris_.empty() || self_grid_head_.empty()) return;
    const double cell = self_cell_;
    if (static_cast<int>(self_seen_.size()) < static_cast<int>(m)) self_seen_.assign(m, 0);
    auto& candidates = self_candidates_;
    candidates.clear();
    const size_t grid_mask = self_grid_head_.size() - 1;
    const int32_t* grid_head = self_grid_head_.data();
    const uint64_t* cell_keys = self_grid_cell_keys_.data();
    const uint32_t* cell_offsets = self_grid_cell_offsets_.data();
    const uint32_t* cell_tris = self_grid_cell_tris_.data();
    auto find_cell_head = [&](uint64_t key) -> int32_t {
        uint64_t mixed = key * 0x9E3779B97F4A7C15ull;
        mixed ^= mixed >> 32;
        size_t h = static_cast<size_t>(mixed) & grid_mask;
        for (;;) {
            const int32_t cid = grid_head[h];
            if (cid < 0) return -1;
            if (cell_keys[cid] == key) return cid;
            h = (h + 1) & grid_mask;
        }
    };
    const uint32_t self_stride = static_cast<uint32_t>(std::max(1, slice_stride_));
    const uint32_t self_begin = n > 0 ? std::min<uint32_t>(slice_offset_, n - 1) : 0;
    for (uint32_t i = self_begin; i < n; i += self_stride) {
        // A fresh dedupe stamp per vertex: the same triangle may be a candidate
        // for many different vertices in the same pass.
        ++self_seen_gen_;
        if (self_seen_gen_ <= 0) {
            std::fill(self_seen_.begin(), self_seen_.end(), 0);
            self_seen_gen_ = 1;
        }
        const Vec3 p = pos_[i];
        // Triangles are inserted into every cell overlapped by their bbox
        // expanded by self_thickness. Any triangle within thickness of p is
        // therefore guaranteed to sit in a cell covering [p - cell/2, p + cell/2]
        // (plus thickness slack for small per-pass contact corrections). This
        // scans at most 2 cells per axis instead of the full 3x3x3 block.
        const double qpad = std::max(thickness, cell * 0.25);
        const int64_t cx0 = static_cast<int64_t>(std::floor((p.x - qpad) / cell));
        const int64_t cx1 = static_cast<int64_t>(std::floor((p.x + qpad) / cell));
        const int64_t cy0 = static_cast<int64_t>(std::floor((p.y - qpad) / cell));
        const int64_t cy1 = static_cast<int64_t>(std::floor((p.y + qpad) / cell));
        const int64_t cz0 = static_cast<int64_t>(std::floor((p.z - qpad) / cell));
        const int64_t cz1 = static_cast<int64_t>(std::floor((p.z + qpad) / cell));
        candidates.clear();
        for (int64_t ix = cx0; ix <= cx1; ++ix) {
            for (int64_t iy = cy0; iy <= cy1; ++iy) {
                for (int64_t iz = cz0; iz <= cz1; ++iz) {
                    const int32_t cid = find_cell_head(cell_key(ix, iy, iz));
                    if (cid < 0) continue;
                    // CSR cells are stored in insertion order; traverse backwards to
                    // keep the exact newest-first (LIFO) order of the old linked list.
                    const uint32_t begin = cell_offsets[cid];
                    const uint32_t end = cell_offsets[cid + 1];
                    for (uint32_t k = end; k > begin; --k) {
                        const uint32_t t = cell_tris[k - 1];
                        if (self_seen_[t] == self_seen_gen_) continue;
                        self_seen_[t] = self_seen_gen_;
                        candidates.push_back(t);
                    }
                }
            }
        }
        if (candidates.empty()) continue;
        for (uint32_t t : candidates) {
            const uint32_t a = scene_.triangles[static_cast<size_t>(t) * 3 + 0];
            const uint32_t b = scene_.triangles[static_cast<size_t>(t) * 3 + 1];
            const uint32_t c = scene_.triangles[static_cast<size_t>(t) * 3 + 2];
            if (a >= n || b >= n || c >= n) continue;
            // Cheap AABB reject before adjacency lookup / closest-point math.
            if (point_aabb_dist2(pos_[i], self_tri_min_[t], self_tri_max_[t]) > thickness * thickness) continue;
            if (is_self_adjacent(i, a, b, c)) continue;
            const ClosestPoint cp = closest_point_on_triangle(pos_[i], pos_[a], pos_[b], pos_[c]);
            Vec3 tri_n = cross(pos_[b] - pos_[a], pos_[c] - pos_[a]);
            const double tri_len = length(tri_n);
            if (tri_len < 1e-12) continue;
            tri_n = tri_n * (1.0 / tri_len);
            const bool inside = cp.u > 1e-9 && cp.v > 1e-9 && cp.w > 1e-9;
            // Keep the vertex on the side it occupied before this substep: for interior
            // projections use the triangle plane normal, for edges/corners use the vector
            // from the closest point to the previous position.
            const Vec3 side_vec = prev_[i] - cp.q;
            const double side_len = length(side_vec);
            Vec3 nrm;
            if (inside || side_len < 1e-9) {
                nrm = dot(side_vec, tri_n) >= 0.0 ? tri_n : tri_n * -1.0;
            } else {
                nrm = side_vec * (1.0 / side_len);
            }
            const double sd = dot(pos_[i] - cp.q, nrm);
            if (sd >= thickness) continue;
            const double gap = thickness - sd;
            stats_.self_collision_max_depth = std::max(stats_.self_collision_max_depth, gap);
            const double wi = inv_mass_[i];
            const double wa = inv_mass_[a];
            const double wb = inv_mass_[b];
            const double wc = inv_mass_[c];
            const double denom = wi + cp.u * cp.u * wa + cp.v * cp.v * wb + cp.w * cp.w * wc;
            if (denom <= 1e-14) continue;
            const double lambda = gap / denom;
            pos_[i] += nrm * (wi * lambda);
            pos_[a] -= nrm * (cp.u * wa * lambda);
            pos_[b] -= nrm * (cp.v * wb * lambda);
            pos_[c] -= nrm * (cp.w * wc * lambda);
            contact_normal_[i] = nrm;
            if (!contact_flag_[i]) {
                contact_flag_[i] = 1;
            }
            stats_.self_collisions += 1;
        }
    }
}

void Solver::pin_special_vertices() {
    for (uint32_t i : pinned_indices_) {
        pos_[i] = pin_targets_[i];
    }
    if (grab_.active) {
        const size_t count = std::min(grab_.indices.size(), grab_.offsets.size());
        for (size_t k = 0; k < count; ++k) {
            const uint32_t i = grab_.indices[k];
            if (!pinned_[i]) pos_[i] = grab_.target + grab_.offsets[k];
        }
    }
}

bool Solver::check_finite(std::string& error) const {
    for (uint32_t i = 0; i < pos_.size(); ++i) {
        if (!is_finite(pos_[i]) || !is_finite(vel_[i])) {
            error = "non-finite simulation state at vertex " + std::to_string(i);
            return false;
        }
    }
    return true;
}

bool Solver::run_gpu_step(int substeps, int iterations, int col_iters, double h, double damp_factor,
                          std::string& error) {
    if (!gpu_ || !gpu_ready_) {
        error = "OpenCL accelerator is not ready";
        return false;
    }
    const uint32_t n = scene_.vertex_count();
    std::vector<float> pos3(static_cast<size_t>(n) * 3), prev3(static_cast<size_t>(n) * 3),
        vel3(static_cast<size_t>(n) * 3), pin3(static_cast<size_t>(n) * 3),
        grab3(static_cast<size_t>(n) * 3), inv_eff(n, 0.0f);
    std::vector<uint8_t> flags(n, 0);
    auto to_f3 = [n](const std::vector<Vec3>& src, std::vector<float>& dst) {
        for (uint32_t i = 0; i < n; ++i) {
            dst[i * 3 + 0] = static_cast<float>(src[i].x);
            dst[i * 3 + 1] = static_cast<float>(src[i].y);
            dst[i * 3 + 2] = static_cast<float>(src[i].z);
        }
    };
    auto from_f3 = [n](const std::vector<float>& src, std::vector<Vec3>& dst) {
        for (uint32_t i = 0; i < n; ++i) {
            dst[i] = Vec3{src[i * 3 + 0], src[i * 3 + 1], src[i * 3 + 2]};
        }
    };
    to_f3(pos_, pos3);
    to_f3(prev_, prev3);
    to_f3(vel_, vel3);
    to_f3(pin_targets_, pin3);
    to_f3(grab_offset_by_vertex_, grab3);
    for (uint32_t i = 0; i < n; ++i) {
        bool pin = pinned_[i] != 0;
        bool grab = grab_.active && grabbed_[i] != 0;
        if (pin) flags[i] |= 1;
        if (grab) flags[i] |= 2;
        inv_eff[i] = (pin || grab) ? 0.0f : static_cast<float>(inv_mass_[i]);
    }
    if (!gpu_->upload_state(pos3, prev3, vel3, inv_eff, pin3, grab3, flags,
                            static_cast<float>(grab_.target.x), static_cast<float>(grab_.target.y),
                            static_cast<float>(grab_.target.z), static_cast<float>(grab_.velocity.x),
                            static_cast<float>(grab_.velocity.y), static_cast<float>(grab_.velocity.z),
                            error)) {
        return false;
    }
    for (int s = 0; s < substeps; ++s) {
        std::fill(contact_flag_.begin(), contact_flag_.end(), 0);
        if (!gpu_->predict(static_cast<float>(h), static_cast<float>(damp_factor),
                           static_cast<float>(config_.gravity.x), static_cast<float>(config_.gravity.y),
                           static_cast<float>(config_.gravity.z), grab_.active, error)) {
            return false;
        }
        if (!gpu_->reset_lambdas(error)) return false;
        bool local_pos_prev_synced = false;
        bool local_vel_synced = false;
        for (int it = 0; it < iterations; ++it) {
            const auto t_c0 = Clock::now();
            if (!gpu_->solve_constraints(static_cast<float>(h), error)) return false;
            stats_.constraint_ms += ms_between(t_c0, Clock::now());

            const auto t_col0 = Clock::now();
            const bool final_iteration = (it == iterations - 1);
            const bool run_self = config_.collision.self_collision && final_iteration;
            // Collider projection runs once per substep on the final constraint
            // iteration. Running it inside every constraint iteration used to
            // multiply BVH/swept queries by 8x at full quality while adding
            // little visual gain (the final pass is the one that defines the
            // returned positions).
            const bool run_colliders = final_iteration;
            if (run_colliders || run_self) {
                // Bring GPU positions/prev back to the CPU for BVH mesh/self collision.
                // The optional partial read skips velocity; if the backend does
                // not implement it (returns false with empty error) use the full read.
                if (gpu_->download_collision_state(pos3, prev3, error)) {
                    local_pos_prev_synced = true;
                    local_vel_synced = false;
                } else {
                    if (!error.empty()) return false;
                    if (!gpu_->download_state(pos3, prev3, vel3, error)) return false;
                    local_pos_prev_synced = true;
                    local_vel_synced = true;
                }
                from_f3(pos3, pos_);
                from_f3(prev3, prev_);
                if (run_colliders) {
                    for (int ci = 0; ci < col_iters; ++ci) {
                        solve_colliders(ci == 0);
                        pin_special_vertices();
                    }
                }
                if (run_self) {
                    solve_self_collisions();
                    pin_special_vertices();
                }
                to_f3(pos_, pos3);
                if (!gpu_->upload_positions(pos3, error)) return false;
            }
            stats_.collision_ms += ms_between(t_col0, Clock::now());
        }
        // Fetch only velocities after the final collision pass. Positions were
        // just uploaded and prev was received above; fetching them again was a
        // redundant full-state roundtrip every substep.
        if (!local_pos_prev_synced) return false;
        if (!local_vel_synced) {
            if (gpu_->download_velocities(vel3, error)) {
                // vel3 now holds device velocities.
            } else {
                if (!error.empty()) return false;
                if (!gpu_->download_state(pos3, prev3, vel3, error)) return false;
                from_f3(pos3, pos_);
                from_f3(prev3, prev_);
            }
        }
        from_f3(pos3, pos_);
        from_f3(prev3, prev_);
        from_f3(vel3, vel_);
        for (uint32_t i = 0; i < n; ++i) {
            if (pinned_[i]) {
                vel_[i] = Vec3{};
                continue;
            }
            if (grab_.active && grabbed_[i]) {
                vel_[i] = grab_.velocity;
                continue;
            }
            Vec3 v = (pos_[i] - prev_[i]) * (1.0 / h);
            if (contact_flag_[i]) {
                const Vec3 nrm = contact_normal_[i];
                const double vn = dot(v, nrm);
                Vec3 vt = v - nrm * vn;
                const double mu = std::clamp(config_.material.friction, 0.0, 1.0);
                v = vt * (1.0 - mu);
            }
            vel_[i] = v;
        }
        if (s + 1 < substeps) {
            // Positions were uploaded after the final collision pass; only
            // velocities changed here, so avoid re-uploading positions.
            to_f3(vel_, vel3);
            if (gpu_->upload_velocities(vel3, error)) {
                // done
            } else {
                if (!error.empty()) return false;
                to_f3(pos_, pos3);
                if (!gpu_->upload_motion(pos3, vel3, error)) return false;
            }
        }
    }
    return true;
}

bool Solver::step(std::string& error) {
    if (!initialized_) {
        error = "solver not initialized";
        return false;
    }
    const auto t_all0 = Clock::now();
    stats_.collisions = 0;
    stats_.self_collisions = 0;
    stats_.collision_max_depth = 0.0;
    stats_.self_collision_max_depth = 0.0;
    stats_.constraint_ms = 0.0;
    stats_.collision_ms = 0.0;
    stats_.gpu_used = false;
    int eff_substeps = std::clamp(config_.substeps, 1, 64);
    int eff_iterations = std::clamp(config_.iterations, 1, 64);
    int eff_col_iters = std::clamp(config_.collision.iterations, 1, 16);
    slice_stride_ = 1;
    if (quality_level_ == 1) {
        eff_substeps = std::max(eff_substeps >= 2 ? 2 : 1, (eff_substeps + 1) / 2);
        const int half_i = std::max(1, (eff_iterations + 1) / 2);
        eff_iterations = std::min(eff_iterations, std::max(std::min(eff_iterations, 4), half_i));
        eff_col_iters = std::max(1, (eff_col_iters + 1) / 2);
    } else if (quality_level_ == 2) {
        eff_substeps = 1;
        eff_iterations = std::min(eff_iterations, 4);
        eff_col_iters = 1;
    } else if (quality_level_ == 3) {
        eff_substeps = 1;
        eff_iterations = std::min(eff_iterations, 3);
        eff_col_iters = 1;
        slice_stride_ = 2;
    } else if (quality_level_ == 4) {
        eff_substeps = 1;
        eff_iterations = std::min(eff_iterations, 3);
        eff_col_iters = 1;
        slice_stride_ = 3;
    } else if (quality_level_ >= 5) {
        eff_substeps = 1;
        eff_iterations = std::min(eff_iterations, 3);
        eff_col_iters = 1;
        slice_stride_ = 4;
    }
    slice_stride_ = std::max(1, slice_stride_);
    stats_.iterations = eff_iterations;
    stats_.substeps = eff_substeps;
    stats_.collision_iterations = eff_col_iters;
    stats_.slice_stride = slice_stride_;
    stats_.quality_level = quality_level_;

    if (grab_.active) {
        if (!grab_has_step_target_) {
            grab_step_start_target_ = grab_.target;
            grab_has_step_target_ = true;
            grab_.velocity = Vec3{};
        } else {
            grab_.velocity = (grab_.target - grab_step_start_target_) * (1.0 / config_.dt);
            grab_step_start_target_ = grab_.target;
        }
    }

    const int substeps = eff_substeps;
    const double h = config_.dt / static_cast<double>(substeps);
    current_h_ = h;
    const double damp_factor = std::exp(-config_.damping * h);
    const int n = static_cast<int>(pos_.size());

    bool gpu_done = false;
    if (gpu_ready_ && gpu_) {
        const std::vector<Vec3> pos_backup = pos_;
        const std::vector<Vec3> prev_backup = prev_;
        const std::vector<Vec3> vel_backup = vel_;
        std::string gerr;
        if (run_gpu_step(substeps, eff_iterations, eff_col_iters, h, damp_factor, gerr)) {
            gpu_done = true;
            stats_.gpu_used = true;
        } else {
            // GPU failure must never break the user's simulation: restore the
            // step-start state and finish this step on the CPU reference path.
            pos_ = pos_backup;
            prev_ = prev_backup;
            vel_ = vel_backup;
            stats_.collisions = 0;
            stats_.self_collisions = 0;
            stats_.collision_max_depth = 0.0;
            stats_.self_collision_max_depth = 0.0;
            stats_.constraint_ms = 0.0;
            stats_.collision_ms = 0.0;
            backend_note_ = "OpenCL runtime failure, fell back to CPU: " + gerr;
            backend_name_ = "cpu";
            gpu_.reset();
            gpu_ready_ = false;
        }
    }
    if (!gpu_done) {
    prepare_constraint_cache();
    const Vec3 gravity_h = config_.gravity * h;
    const double inv_h = 1.0 / h;
    for (int s = 0; s < substeps; ++s) {
        // Predict.
        for (int i = 0; i < n; ++i) {
            if (pinned_[i]) {
                pos_[i] = pin_targets_[i];
                vel_[i] = {0, 0, 0};
                prev_[i] = pos_[i];
                continue;
            }
            if (grab_.active && grabbed_[i]) {
                pos_[i] = grab_.target + grab_offset_by_vertex_[i];
                prev_[i] = pos_[i];
                vel_[i] = grab_.velocity;
                continue;
            }
            prev_[i] = pos_[i];
            vel_[i] += gravity_h;
            vel_[i] *= damp_factor;
            pos_[i] += vel_[i] * h;
        }
        std::fill(contact_flag_.begin(), contact_flag_.end(), 0);

        for (int it = 0; it < eff_iterations; ++it) {
            const auto t_c0 = Clock::now();
            const bool final_iteration = (it == eff_iterations - 1);
            if (it == 0) {
                if (final_iteration) {
                    solve_stretch<true, true>();
                    solve_bend<true, true>();
                } else {
                    solve_stretch<true, false>();
                    solve_bend<true, false>();
                }
            } else if (final_iteration) {
                solve_stretch<false, true>();
                solve_bend<false, true>();
            } else {
                solve_stretch<false, false>();
                solve_bend<false, false>();
            }
            pin_special_vertices();
            stats_.constraint_ms += ms_between(t_c0, Clock::now());

            const auto t_col0 = Clock::now();
            // Self-collision is by far the most expensive pass. Run it exactly
            // once per substep (after the collider iterations on the final
            // constraint iteration), NOT once per collision sub-iteration:
            // collision.iterations>1 used to multiply self-collision cost by up
            // to 16x per frame and was the main cause of 300ms+ frames.
            const bool run_self = config_.collision.self_collision && final_iteration;
            // Project colliders and self-collision once per substep on the final
            // constraint iteration (with the configured collision sub-iterations).
            // Earlier iterations are pure XPBD constraint passes, which cuts the
            // expensive swept BVH queries by the constraint iteration count
            // without changing the final projected state.
            const bool run_colliders = final_iteration;
            if (run_colliders) {
                for (int ci = 0; ci < eff_col_iters; ++ci) {
                    solve_colliders(ci == 0);
                    pin_special_vertices();
                }
            }
            if (run_self) {
                solve_self_collisions();
                pin_special_vertices();
            }
            stats_.collision_ms += ms_between(t_col0, Clock::now());
        }

        // Velocity update and contact friction.
        for (int i = 0; i < n; ++i) {
            if (pinned_[i]) {
                vel_[i] = {0, 0, 0};
                continue;
            }
            if (grab_.active && grabbed_[i]) {
                vel_[i] = grab_.velocity;
                continue;
            }
            Vec3 v = (pos_[i] - prev_[i]) * inv_h;
            if (contact_flag_[i]) {
                const Vec3 nrm = contact_normal_[i];
                // Position projection can create artificial outward normal velocity
                // when a collider moves into the cloth (or a vertex is deeply
                // corrected). Contacts are inelastic along the normal: drop the
                // normal component in both directions, then damp tangential motion.
                const double vn = dot(v, nrm);
                Vec3 vt = v - nrm * vn;
                const double mu = std::clamp(config_.material.friction, 0.0, 1.0);
                v = vt * (1.0 - mu);
            }
            vel_[i] = v;
        }
    }
    }

    // The previous collider geometry/pose is only needed for the first step after an update.
    for (auto& accel : mesh_accels_) {
        if (accel.prev_active) {
            accel.prev_verts = accel.verts;
            accel.prev_pose = accel.pose;
            accel.inv_prev_pose = accel.inv_pose;
            accel.prev_pose_active = false;
            accel.prev_active = false;
            accel.prev_max_disp = 0.0;
        }
    }

    double max_err = 0.0;
    double max_ratio = 1.0;
    double min_ratio = 1.0;
    double sum_ratio = 0.0;
    uint32_t ratio_count = 0;
    // Regular edges and shear diagonals only; seams (rest=0) are reported
    // separately below and must not count as 100% stretch. Keeping the two
    // ranges separate avoids a per-constraint seam-range branch in this
    // diagnostics pass, and precomputed 1/rest replaces one division per edge.
    auto accumulate_stretch_diag = [&](size_t ci) {
        const auto& c = stretch_[ci];
        const double len = length(pos_[c.b] - pos_[c.a]);
        max_err = std::max(max_err, std::fabs(len - c.rest));
        const double inv_rest = stretch_inv_rest_[ci];
        if (inv_rest > 0.0) {
            const double ratio = len * inv_rest;
            if (ratio_count == 0) {
                max_ratio = ratio;
                min_ratio = ratio;
            } else {
                max_ratio = std::max(max_ratio, ratio);
                min_ratio = std::min(min_ratio, ratio);
            }
            sum_ratio += ratio;
            ++ratio_count;
        }
    };
    for (size_t ci = 0; ci < edge_constraint_count_; ++ci) {
        accumulate_stretch_diag(ci);
    }
    for (size_t ci = 0; ci < shear_constraint_count_; ++ci) {
        accumulate_stretch_diag(shear_constraint_begin_ + ci);
    }
    for (const auto& c : bend_) {
        double len = length(pos_[c.b] - pos_[c.a]);
        max_err = std::max(max_err, std::fabs(len - c.rest));
    }
    double seam_max = 0.0;
    double seam_sum = 0.0;
    uint32_t seam_seen = 0;
    for (size_t si = 0; si < seam_constraint_count_; ++si) {
        const auto& c = stretch_[seam_constraint_begin_ + si];
        const double len = length(pos_[c.b] - pos_[c.a]);
        seam_max = std::max(seam_max, len);
        seam_sum += len;
        ++seam_seen;
    }
    stats_.constraint_max_error = max_err;
    stats_.stretch_max_ratio = max_ratio;
    stats_.stretch_min_ratio = min_ratio;
    stats_.stretch_mean_ratio = ratio_count > 0 ? sum_ratio / static_cast<double>(ratio_count) : 1.0;
    stats_.seam_max_error = seam_max;
    stats_.seam_mean_error = seam_seen > 0 ? seam_sum / static_cast<double>(seam_seen) : 0.0;
    stats_.stretch_constraint_count = static_cast<uint32_t>(edge_constraint_count_);
    stats_.shear_constraint_count = static_cast<uint32_t>(shear_constraint_count_);
    stats_.seam_constraint_count = static_cast<uint32_t>(seam_seen);

    bool ok = check_finite(error);
    if (!ok) {
        stats_.stable = false;
        stats_.step_ms = ms_between(t_all0, Clock::now());
        return false;
    }
    stats_.stable = true;
    stats_.step_ms = ms_between(t_all0, Clock::now());
    if (slice_stride_ > 1) {
        slice_offset_ = (slice_offset_ + 1u) % static_cast<uint32_t>(slice_stride_);
    } else {
        slice_offset_ = 0;
    }
    frame_index_ += 1;
    sim_time_ += config_.dt;
    rebuild_f32();
    return true;
}

void Solver::rebuild_f32() {
    const size_t n = pos_.size();
    if (frame_positions_.size() != n * 3) frame_positions_.resize(n * 3);
    for (size_t i = 0; i < n; ++i) {
        frame_positions_[i * 3 + 0] = static_cast<float>(pos_[i].x);
        frame_positions_[i * 3 + 1] = static_cast<float>(pos_[i].y);
        frame_positions_[i * 3 + 2] = static_cast<float>(pos_[i].z);
    }
}

}  // namespace csp
