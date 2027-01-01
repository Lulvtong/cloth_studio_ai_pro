#pragma once

#include <cmath>
#include <cstdint>
#include <string>
#include <vector>

namespace csp {

struct Vec3 {
    double x = 0.0;
    double y = 0.0;
    double z = 0.0;

    Vec3() = default;
    Vec3(double x_, double y_, double z_) : x(x_), y(y_), z(z_) {}
    Vec3 operator+(const Vec3& o) const { return {x + o.x, y + o.y, z + o.z}; }
    Vec3 operator-(const Vec3& o) const { return {x - o.x, y - o.y, z - o.z}; }
    Vec3 operator*(double s) const { return {x * s, y * s, z * s}; }
    Vec3& operator+=(const Vec3& o) { x += o.x; y += o.y; z += o.z; return *this; }
    Vec3& operator-=(const Vec3& o) { x -= o.x; y -= o.y; z -= o.z; return *this; }
    Vec3& operator*=(double s) { x *= s; y *= s; z *= s; return *this; }
};

inline double dot(const Vec3& a, const Vec3& b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
inline Vec3 cross(const Vec3& a, const Vec3& b) {
    return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x};
}
inline double length(const Vec3& v) { return std::sqrt(dot(v, v)); }
inline bool is_finite(const Vec3& v) {
    return std::isfinite(v.x) && std::isfinite(v.y) && std::isfinite(v.z);
}

struct MaterialParams {
    double density = 0.2;             // kg/m^2
    double stretch_compliance = 0.0;  // m/N (XPBD)
    double bend_compliance = 0.0;     // m/N (XPBD)
    double shear_compliance = 5e-5;   // m/N (XPBD); used by Blender-generated shear constraints
    // Anisotropic stretch prototype (P0-06): warp/weft direction compliance.
    // When anisotropic is false, stretch_compliance is used for all edges.
    bool anisotropic = false;
    double warp_compliance = 5e-5;    // m/N (XPBD) along warp_dir
    double weft_compliance = 5e-5;    // m/N (XPBD) perpendicular to warp_dir
    Vec3 warp_dir{1.0, 0.0, 0.0};     // engine world space (Y up)
    double damping = 0.01;
    double friction = 0.3;
    double thickness = 0.001;         // m
};

struct CollisionSettings {
    double thickness = 0.001;     // cloth vs collider offset (m)
    double self_thickness = 0.003; // cloth vs cloth separation (m)
    int iterations = 1;
    bool self_collision = false;
};

struct CollisionObject {
    enum class Type { Sphere, Plane, Mesh };
    std::string id;
    Type type = Type::Sphere;
    Vec3 center;        // sphere
    double radius = 0.0;
    Vec3 point;         // plane
    Vec3 normal{0, 1, 0};
    // Static triangle mesh collider (Type::Mesh), engine world coordinates.
    std::vector<float> mesh_positions;   // 3 * mesh_vertex_count
    std::vector<uint32_t> mesh_triangles; // 3 * mesh_triangle_count
    uint32_t mesh_vertex_count() const { return static_cast<uint32_t>(mesh_positions.size() / 3); }
    uint32_t mesh_triangle_count() const { return static_cast<uint32_t>(mesh_triangles.size() / 3); }
};

struct Pin {
    std::vector<uint32_t> indices;
    // Optional per-vertex pin weights, parallel to indices.  Empty means the
    // legacy binary semantics (all indices weight 1.0).  Values are clamped to
    // [0, 1]: 1.0 is a hard pin, 0 < w < 1 is a soft pin that is blended toward
    // the anchor every solver pass.
    std::vector<double> weights;
    bool has_target = false;
    Vec3 target;
};

struct Seam {
    uint32_t a = 0;
    uint32_t b = 0;
    double compliance = 5e-5;  // m/N (XPBD); pulls paired stitch vertices together (rest length 0)
};

// Shear constraint: rest-length distance constraint across a quad diagonal that
// is not a mesh stretch edge. Resists in-plane shear independently from stretch.
struct ShearConstraint {
    uint32_t a = 0;
    uint32_t b = 0;
    double rest = 0.0;
    double compliance = 5e-5;  // m/N (XPBD)
};

struct Scene {
    std::string id = "scene_1";
    std::string unit = "m";
    uint64_t topology_version = 1;
    std::vector<float> rest_positions;   // 3 * vertex_count
    std::vector<uint32_t> triangles;     // 3 * triangle_count
    std::vector<Pin> pins;
    std::vector<Seam> seams;
    std::vector<ShearConstraint> shears;
    std::vector<CollisionObject> collisions;

    uint32_t vertex_count() const { return static_cast<uint32_t>(rest_positions.size() / 3); }
    uint32_t triangle_count() const { return static_cast<uint32_t>(triangles.size() / 3); }
};

struct SimConfig {
    double dt = 1.0 / 60.0;
    int substeps = 4;
    int iterations = 8;
    Vec3 gravity{0.0, -9.81, 0.0};
    double damping = 0.01;
    int preview_every = 1;
    uint64_t seed = 1;
    MaterialParams material;
    CollisionSettings collision;
    // When true the engine may temporarily lower internal substeps/iterations
    // to keep the simulation interactive (real-time frame pacing). Blender sends
    // this by default; protocol tests that omit it keep exact configured quality.
    bool realtime_priority = false;
};

}  // namespace csp
