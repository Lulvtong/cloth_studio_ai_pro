#include "csp/garment.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <map>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace csp::garment {
namespace {

constexpr double kEps = 1e-12;

struct P2 {
    double x = 0.0;
    double y = 0.0;
};

bool finite_num(const json::Value& v) {
    return v.is_number() && std::isfinite(v.number);
}

bool is_int_value(const json::Value& v) {
    return finite_num(v) && std::floor(v.number) == v.number;
}

void add_error(ValidationResult& r, const std::string& path, const std::string& msg) {
    r.errors.push_back({path, msg});
}

void add_warning(ValidationResult& r, const std::string& path, const std::string& msg) {
    r.warnings.push_back({path, msg});
}

std::string idx_path(const std::string& base, size_t i) {
    return base + "[" + std::to_string(i) + "]";
}

bool get_required_string(const json::Value& obj, const std::string& key, const std::string& path,
                         ValidationResult& r, std::string& out) {
    const json::Value* v = obj.find(key);
    if (!v || !v->is_string() || v->as_string().empty()) {
        add_error(r, path + "." + key, "required non-empty string");
        return false;
    }
    out = v->as_string();
    return true;
}

bool get_optional_string(const json::Value& obj, const std::string& key, const std::string& path,
                         ValidationResult& r, std::string& out, bool& present) {
    const json::Value* v = obj.find(key);
    present = (v != nullptr);
    if (!present) return true;
    if (!v->is_string()) {
        add_error(r, path + "." + key, "must be a string");
        return false;
    }
    out = v->as_string();
    return true;
}

bool get_number_range(const json::Value& obj, const std::string& key, const std::string& path,
                      ValidationResult& r, double lo, double hi, bool required, double& out,
                      bool& present) {
    const json::Value* v = obj.find(key);
    present = (v != nullptr);
    if (!present) {
        if (required) add_error(r, path + "." + key, "required number");
        return !required;
    }
    if (!finite_num(*v)) {
        add_error(r, path + "." + key, "must be a finite number");
        return false;
    }
    out = v->number;
    if (out < lo || out > hi) {
        add_error(r, path + "." + key, "must be in [" + std::to_string(lo) + ", " + std::to_string(hi) + "]");
        return false;
    }
    return true;
}

bool get_int_range(const json::Value& obj, const std::string& key, const std::string& path,
                   ValidationResult& r, long long lo, long long hi, bool required, long long& out,
                   bool& present) {
    const json::Value* v = obj.find(key);
    present = (v != nullptr);
    if (!present) {
        if (required) add_error(r, path + "." + key, "required integer");
        return !required;
    }
    if (!is_int_value(*v)) {
        add_error(r, path + "." + key, "must be an integer");
        return false;
    }
    const double d = v->number;
    if (d < static_cast<double>(lo) || d > static_cast<double>(hi)) {
        add_error(r, path + "." + key,
                  "must be in [" + std::to_string(lo) + ", " + std::to_string(hi) + "]");
        return false;
    }
    out = static_cast<long long>(d);
    return true;
}

bool get_bool_field(const json::Value& obj, const std::string& key, const std::string& path,
                    ValidationResult& r, bool required, bool& out, bool& present) {
    const json::Value* v = obj.find(key);
    present = (v != nullptr);
    if (!present) {
        if (required) add_error(r, path + "." + key, "required boolean");
        return !required;
    }
    if (!v->is_bool()) {
        add_error(r, path + "." + key, "must be a boolean");
        return false;
    }
    out = v->boolean;
    return true;
}

bool read_point2(const json::Value& v, P2& p) {
    if (!v.is_array() || v.array.size() != 2 || !finite_num(v.array[0]) || !finite_num(v.array[1])) {
        return false;
    }
    p = {v.array[0].number, v.array[1].number};
    return true;
}

bool read_point3(const json::Value& v) {
    return v.is_array() && v.array.size() == 3 && finite_num(v.array[0]) && finite_num(v.array[1]) &&
           finite_num(v.array[2]);
}

bool read_polygon(const json::Value& arr, const std::string& path, std::vector<P2>& pts,
                  ValidationResult& r) {
    pts.clear();
    if (!arr.is_array() || arr.array.size() < 3) {
        add_error(r, path, "polygon must be an array with at least 3 points");
        return false;
    }
    for (size_t i = 0; i < arr.array.size(); ++i) {
        P2 p;
        if (!read_point2(arr.array[i], p)) {
            add_error(r, idx_path(path, i), "point must be [x, y] finite numbers");
            return false;
        }
        pts.push_back(p);
    }
    if (pts.size() >= 2 && std::fabs(pts.front().x - pts.back().x) <= kEps &&
        std::fabs(pts.front().y - pts.back().y) <= kEps) {
        pts.pop_back();  // accept explicitly closed rings
    }
    if (pts.size() < 3) {
        add_error(r, path, "polygon has fewer than 3 distinct points");
        return false;
    }
    for (size_t i = 0; i < pts.size(); ++i) {
        const P2& a = pts[i];
        const P2& b = pts[(i + 1) % pts.size()];
        if (std::fabs(a.x - b.x) <= kEps && std::fabs(a.y - b.y) <= kEps) {
            add_error(r, idx_path(path, i), "duplicate consecutive point in polygon");
            return false;
        }
    }
    return true;
}

double polygon_area(const std::vector<P2>& pts) {
    double s = 0.0;
    for (size_t i = 0; i < pts.size(); ++i) {
        const P2& a = pts[i];
        const P2& b = pts[(i + 1) % pts.size()];
        s += a.x * b.y - b.x * a.y;
    }
    return 0.5 * s;
}

double cross2(const P2& a, const P2& b, const P2& c) {
    return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
}

bool point_on_segment(const P2& p, const P2& a, const P2& b) {
    if (std::fabs(cross2(a, b, p)) > 1e-11) return false;
    return p.x >= std::min(a.x, b.x) - 1e-11 && p.x <= std::max(a.x, b.x) + 1e-11 &&
           p.y >= std::min(a.y, b.y) - 1e-11 && p.y <= std::max(a.y, b.y) + 1e-11;
}

bool segments_intersect(const P2& a, const P2& b, const P2& c, const P2& d) {
    const double d1 = cross2(c, d, a);
    const double d2 = cross2(c, d, b);
    const double d3 = cross2(a, b, c);
    const double d4 = cross2(a, b, d);
    if (((d1 > 1e-11 && d2 < -1e-11) || (d1 < -1e-11 && d2 > 1e-11)) &&
        ((d3 > 1e-11 && d4 < -1e-11) || (d3 < -1e-11 && d4 > 1e-11))) {
        return true;
    }
    if (std::fabs(d1) <= 1e-11 && point_on_segment(a, c, d)) return true;
    if (std::fabs(d2) <= 1e-11 && point_on_segment(b, c, d)) return true;
    if (std::fabs(d3) <= 1e-11 && point_on_segment(c, a, b)) return true;
    if (std::fabs(d4) <= 1e-11 && point_on_segment(d, a, b)) return true;
    return false;
}

bool ring_self_intersects(const std::vector<P2>& pts) {
    const size_t n = pts.size();
    for (size_t i = 0; i < n; ++i) {
        const P2& a = pts[i];
        const P2& b = pts[(i + 1) % n];
        for (size_t j = i + 1; j < n; ++j) {
            if (j == i + 1 || (i == 0 && j == n - 1)) continue;
            const P2& c = pts[j];
            const P2& d = pts[(j + 1) % n];
            if (segments_intersect(a, b, c, d)) return true;
        }
    }
    return false;
}

bool rings_intersect(const std::vector<P2>& a, const std::vector<P2>& b) {
    for (size_t i = 0; i < a.size(); ++i) {
        const P2& a0 = a[i];
        const P2& a1 = a[(i + 1) % a.size()];
        for (size_t j = 0; j < b.size(); ++j) {
            const P2& b0 = b[j];
            const P2& b1 = b[(j + 1) % b.size()];
            if (segments_intersect(a0, a1, b0, b1)) return true;
        }
    }
    return false;
}

bool point_in_polygon(const P2& p, const std::vector<P2>& poly, bool* on_boundary = nullptr) {
    bool inside = false;
    const size_t n = poly.size();
    for (size_t i = 0, j = n - 1; i < n; j = i++) {
        const P2& a = poly[i];
        const P2& b = poly[j];
        if (point_on_segment(p, a, b)) {
            if (on_boundary) *on_boundary = true;
            return true;
        }
        const bool intersect = ((a.y > p.y) != (b.y > p.y)) &&
                               (p.x < (b.x - a.x) * (p.y - a.y) / (b.y - a.y) + a.x);
        if (intersect) inside = !inside;
    }
    if (on_boundary) *on_boundary = false;
    return inside;
}

bool validate_pattern(const json::Value& pattern, const std::string& path, ValidationResult& r) {
    if (!pattern.is_object()) {
        add_error(r, path, "pattern must be an object");
        return false;
    }
    std::vector<P2> outline;
    const json::Value* outline_v = pattern.find("outline");
    if (!outline_v || !read_polygon(*outline_v, path + ".outline", outline, r)) {
        if (!outline_v) add_error(r, path + ".outline", "required outline polygon");
        return false;
    }
    const double outer_area = polygon_area(outline);
    if (outer_area <= kEps) {
        add_error(r, path + ".outline", "outline must be counter-clockwise (positive signed area)");
    }
    if (ring_self_intersects(outline)) {
        add_error(r, path + ".outline", "outline self-intersects");
    }

    double seam_allowance = 0.0;
    bool pa = false;
    get_number_range(pattern, "seam_allowance_m", path, r, 0.0, 10.0, true, seam_allowance, pa);

    std::vector<std::vector<P2>> holes;
    const json::Value* holes_v = pattern.find("holes");
    if (holes_v) {
        if (!holes_v->is_array()) {
            add_error(r, path + ".holes", "holes must be an array of polygons");
        } else {
            for (size_t hi = 0; hi < holes_v->array.size(); ++hi) {
                const std::string hp = idx_path(path + ".holes", hi);
                std::vector<P2> hole;
                if (!read_polygon(holes_v->array[hi], hp, hole, r)) continue;
                if (polygon_area(hole) >= -kEps) {
                    add_error(r, hp, "hole must be clockwise (negative signed area)");
                }
                if (ring_self_intersects(hole)) add_error(r, hp, "hole self-intersects");
                bool boundary = false;
                if (!point_in_polygon(hole.front(), outline, &boundary)) {
                    add_error(r, hp, "hole must lie inside the outline");
                } else if (boundary) {
                    add_error(r, hp, "hole touches the outline boundary");
                }
                if (rings_intersect(outline, hole)) {
                    add_error(r, hp, "hole boundary intersects the outline boundary");
                }
                for (size_t hj = 0; hj < holes.size(); ++hj) {
                    if (rings_intersect(holes[hj], hole)) {
                        add_error(r, hp, "hole intersects another hole");
                    }
                    if (point_in_polygon(hole.front(), holes[hj])) {
                        add_error(r, hp, "hole lies inside another hole");
                    }
                    if (point_in_polygon(holes[hj].front(), hole)) {
                        add_error(r, idx_path(path + ".holes", hj), "hole lies inside another hole");
                    }
                }
                holes.push_back(std::move(hole));
            }
        }
    }

    const json::Value* notches_v = pattern.find("notches");
    if (notches_v) {
        if (!notches_v->is_array()) {
            add_error(r, path + ".notches", "notches must be an array");
        } else {
            std::set<std::string> ids;
            for (size_t i = 0; i < notches_v->array.size(); ++i) {
                const json::Value& n = notches_v->array[i];
                const std::string np = idx_path(path + ".notches", i);
                if (!n.is_object()) {
                    add_error(r, np, "notch must be an object");
                    continue;
                }
                std::string id;
                if (!get_required_string(n, "id", np, r, id)) continue;
                if (!ids.insert(id).second) add_error(r, np + ".id", "duplicate notch id");
                const json::Value* xy = n.find("xy");
                P2 p;
                if (!xy || !read_point2(*xy, p)) add_error(r, np + ".xy", "required [x, y] finite point");
            }
        }
    }

    const json::Value* grain_v = pattern.find("grainline");
    if (grain_v) {
        bool valid = grain_v->is_array() && grain_v->array.size() == 2;
        for (int i = 0; valid && i < 2; ++i) {
            const json::Value& pt = grain_v->array[static_cast<size_t>(i)];
            valid = pt.is_array() && pt.array.size() == 2 && finite_num(pt.array[0]) &&
                    finite_num(pt.array[1]);
        }
        if (!valid) add_error(r, path + ".grainline", "grainline must be two [x, y] points");
    }

    const json::Value* internal_v = pattern.find("internal_lines");
    if (internal_v) {
        if (!internal_v->is_array()) {
            add_error(r, path + ".internal_lines", "internal_lines must be an array of polylines");
        } else {
            for (size_t i = 0; i < internal_v->array.size(); ++i) {
                const json::Value& line = internal_v->array[i];
                const std::string lp = idx_path(path + ".internal_lines", i);
                if (!line.is_array() || line.array.size() < 2) {
                    add_error(r, lp, "polyline must have at least 2 points");
                    continue;
                }
                for (size_t j = 0; j < line.array.size(); ++j) {
                    P2 p;
                    if (!read_point2(line.array[j], p)) {
                        add_error(r, idx_path(lp, j), "point must be [x, y] finite numbers");
                        break;
                    }
                }
            }
        }
    }

    for (const char* key : {"darts", "pleats"}) {
        if (const json::Value* v = pattern.find(key)) {
            if (!v->is_array()) add_error(r, path + "." + key, "must be an array");
        }
    }
    return true;
}

bool validate_mesh(const json::Value& mesh, const std::string& path, ValidationResult& r,
                   size_t& vertex_count) {
    vertex_count = 0;
    if (!mesh.is_object()) {
        add_error(r, path, "mesh must be an object");
        return false;
    }
    const json::Value* verts = mesh.find("vertices_rest");
    if (!verts || !verts->is_array() || verts->array.empty()) {
        add_error(r, path + ".vertices_rest", "required non-empty array of [x, y, z] points");
        return false;
    }
    if (verts->array.size() > 5000000) {
        add_error(r, path + ".vertices_rest", "mesh exceeds 5,000,000 vertices");
        return false;
    }
    vertex_count = verts->array.size();
    for (size_t i = 0; i < verts->array.size(); ++i) {
        const json::Value& p = verts->array[i];
        if (!read_point3(p)) {
            add_error(r, idx_path(path + ".vertices_rest", i), "vertex must be [x, y, z] finite numbers");
            return false;
        }
    }
    const json::Value* tris = mesh.find("triangles");
    if (!tris || !tris->is_array() || tris->array.empty() || tris->array.size() % 3 != 0) {
        add_error(r, path + ".triangles", "required non-empty array of triangle index triples");
        return false;
    }
    const size_t ntri = tris->array.size() / 3;
    if (ntri > 10000000) {
        add_error(r, path + ".triangles", "mesh exceeds 10,000,000 triangles");
        return false;
    }
    for (size_t i = 0; i < tris->array.size(); ++i) {
        const json::Value& idx = tris->array[i];
        if (!is_int_value(idx) || idx.number < 0 || idx.number >= static_cast<double>(vertex_count)) {
            add_error(r, idx_path(path + ".triangles", i), "triangle index out of range");
            return false;
        }
    }
    for (size_t t = 0; t < ntri; ++t) {
        const long long a = static_cast<long long>(tris->array[t * 3].number);
        const long long b = static_cast<long long>(tris->array[t * 3 + 1].number);
        const long long c = static_cast<long long>(tris->array[t * 3 + 2].number);
        if (a == b || b == c || a == c) {
            add_error(r, idx_path(path + ".triangles", t), "degenerate triangle uses repeated vertex");
        }
    }
    const json::Value* loops = mesh.find("boundary_loops");
    if (loops) {
        if (!loops->is_array()) {
            add_error(r, path + ".boundary_loops", "boundary_loops must be an array");
        } else {
            std::set<std::string> loop_ids;
            for (size_t i = 0; i < loops->array.size(); ++i) {
                const json::Value& loop = loops->array[i];
                const std::string lp = idx_path(path + ".boundary_loops", i);
                if (!loop.is_object()) {
                    add_error(r, lp, "boundary loop must be an object");
                    continue;
                }
                std::string lid;
                if (!get_required_string(loop, "loop_id", lp, r, lid)) continue;
                if (!loop_ids.insert(lid).second) add_error(r, lp + ".loop_id", "duplicate loop_id in piece");
                const json::Value* vidx = loop.find("vertex_indices");
                if (!vidx || !vidx->is_array() || vidx->array.size() < 3) {
                    add_error(r, lp + ".vertex_indices", "required array with at least 3 vertex indices");
                    continue;
                }
                for (size_t k = 0; k < vidx->array.size(); ++k) {
                    const json::Value& idx = vidx->array[k];
                    if (!is_int_value(idx) || idx.number < 0 ||
                        idx.number >= static_cast<double>(vertex_count)) {
                        add_error(r, idx_path(lp + ".vertex_indices", k), "vertex index out of range");
                        break;
                    }
                }
            }
        }
    }
    const json::Value* uv = mesh.find("uv");
    if (uv) {
        if (!uv->is_array() || uv->array.size() != vertex_count) {
            add_error(r, path + ".uv", "uv length must equal vertices_rest length");
        } else {
            for (size_t i = 0; i < uv->array.size(); ++i) {
                P2 p;
                if (!read_point2(uv->array[i], p)) {
                    add_error(r, idx_path(path + ".uv", i), "uv must be [u, v] finite numbers");
                    break;
                }
            }
        }
    }
    return true;
}

bool loop_length_from_mesh(const json::Value& piece, const std::string& loop_id, double& out_len) {
    const json::Value* mesh = piece.find("mesh");
    if (!mesh || !mesh->is_object()) return false;
    const json::Value* loops = mesh->find("boundary_loops");
    const json::Value* verts = mesh->find("vertices_rest");
    if (!loops || !loops->is_array() || !verts || !verts->is_array()) return false;
    for (const json::Value& loop : loops->array) {
        if (!loop.is_object() || loop.at("loop_id").as_string() != loop_id) continue;
        const json::Value* vidx = loop.find("vertex_indices");
        if (!vidx || !vidx->is_array() || vidx->array.size() < 2) return false;
        double len = 0.0;
        const size_t n = vidx->array.size();
        for (size_t i = 0; i < n; ++i) {
            const size_t ia = static_cast<size_t>(vidx->array[i].as_i64(-1));
            const size_t ib = static_cast<size_t>(vidx->array[(i + 1) % n].as_i64(-1));
            if (ia >= verts->array.size() || ib >= verts->array.size()) return false;
            const json::Value& a = verts->array[ia];
            const json::Value& b = verts->array[ib];
            if (!read_point3(a) || !read_point3(b)) return false;
            const double dx = a.array[0].number - b.array[0].number;
            const double dy = a.array[1].number - b.array[1].number;
            const double dz = a.array[2].number - b.array[2].number;
            len += std::sqrt(dx * dx + dy * dy + dz * dz);
        }
        out_len = len;
        return true;
    }
    return false;
}

bool validate_fabrics(const json::Value& doc, ValidationResult& r, std::set<std::string>& ids) {
    const json::Value* fabrics = doc.find("fabrics");
    if (!fabrics || !fabrics->is_array() || fabrics->array.empty()) {
        add_error(r, "$.fabrics", "required non-empty array");
        return false;
    }
    bool ok = true;
    for (size_t i = 0; i < fabrics->array.size(); ++i) {
        const json::Value& f = fabrics->array[i];
        const std::string p = idx_path("$.fabrics", i);
        if (!f.is_object()) {
            add_error(r, p, "fabric must be an object");
            ok = false;
            continue;
        }
        std::string id;
        if (!get_required_string(f, "fabric_id", p, r, id)) {
            ok = false;
        } else if (!ids.insert(id).second) {
            add_error(r, p + ".fabric_id", "duplicate fabric_id");
            ok = false;
        }
        std::string name;
        bool present = false;
        get_optional_string(f, "name", p, r, name, present);
        std::string prov;
        bool has_prov = false;
        if (f.contains("provenance")) {
            if (get_optional_string(f, "provenance", p, r, prov, has_prov) && has_prov &&
                prov != "preset" && prov != "estimated" && prov != "measured") {
                add_error(r, p + ".provenance", "must be preset | estimated | measured");
                ok = false;
            }
        }
        const json::Value* params = f.find("params");
        if (!params || !params->is_object()) {
            add_error(r, p + ".params", "required parameter object");
            ok = false;
            continue;
        }
        double val = 0.0;
        bool has = false;
        if (!get_number_range(*params, "density_kg_m2", p + ".params", r, 1e-9, 1e6, true, val, has))
            ok = false;
        if (!get_number_range(*params, "stretch_compliance", p + ".params", r, 0.0, 1.0, true, val, has))
            ok = false;
        if (!get_number_range(*params, "bend_compliance", p + ".params", r, 0.0, 1.0, true, val, has))
            ok = false;
        if (params->contains("shear_compliance") &&
            !get_number_range(*params, "shear_compliance", p + ".params", r, 0.0, 1.0, false, val, has))
            ok = false;
        if (params->contains("poisson_ratio") &&
            !get_number_range(*params, "poisson_ratio", p + ".params", r, -1.0, 0.5, false, val, has))
            ok = false;
        if (params->contains("damping") &&
            !get_number_range(*params, "damping", p + ".params", r, 0.0, 0.999999, false, val, has))
            ok = false;
        if (!get_number_range(*params, "friction", p + ".params", r, 0.0, 1.0, true, val, has))
            ok = false;
        if (!get_number_range(*params, "thickness_m", p + ".params", r, 0.0, 0.1, true, val, has))
            ok = false;
    }
    r.fabric_count = fabrics->array.size();
    return ok;
}

bool validate_pieces(const json::Value& doc, ValidationResult& r,
                     std::map<std::string, const json::Value*>& piece_map) {
    const json::Value* pieces = doc.find("pieces");
    if (!pieces || !pieces->is_array() || pieces->array.empty()) {
        add_error(r, "$.pieces", "required non-empty array");
        return false;
    }
    bool ok = true;
    for (size_t i = 0; i < pieces->array.size(); ++i) {
        const json::Value& piece = pieces->array[i];
        const std::string p = idx_path("$.pieces", i);
        if (!piece.is_object()) {
            add_error(r, p, "piece must be an object");
            ok = false;
            continue;
        }
        std::string id;
        if (!get_required_string(piece, "piece_id", p, r, id)) {
            ok = false;
        } else if (!piece_map.emplace(id, &piece).second) {
            add_error(r, p + ".piece_id", "duplicate piece_id");
            ok = false;
        }
        std::string name;
        bool present = false;
        get_optional_string(piece, "name", p, r, name, present);
        const json::Value* layer = piece.find("layer");
        if (layer && !is_int_value(*layer)) {
            add_error(r, p + ".layer", "layer must be an integer");
            ok = false;
        }
        std::string fabric_id;
        if (!get_required_string(piece, "fabric_id", p, r, fabric_id)) ok = false;
        const json::Value* pattern = piece.find("pattern");
        if (!pattern) {
            add_error(r, p + ".pattern", "required pattern object");
            ok = false;
        } else if (!validate_pattern(*pattern, p + ".pattern", r)) {
            ok = false;
        }
        const json::Value* mesh = piece.find("mesh");
        if (mesh) {
            size_t vc = 0;
            if (!validate_mesh(*mesh, p + ".mesh", r, vc)) ok = false;
        }
    }
    r.piece_count = pieces->array.size();
    return ok;
}

bool side_vertex_indices_valid(const json::Value& side, const json::Value& piece,
                               const std::string& path, ValidationResult& r, bool& valid) {
    valid = true;
    const json::Value* vidx = side.find("vertex_indices");
    if (!vidx) return true;
    if (!vidx->is_array() || vidx->array.size() < 2) {
        add_error(r, path + ".vertex_indices", "must be an array with at least 2 vertex indices");
        valid = false;
        return false;
    }
    const json::Value* mesh = piece.find("mesh");
    if (!mesh || !mesh->is_object()) return true;
    const json::Value* verts = mesh->find("vertices_rest");
    if (!verts || !verts->is_array()) return true;
    const size_t nv = verts->array.size();
    for (size_t i = 0; i < vidx->array.size(); ++i) {
        const json::Value& idx = vidx->array[i];
        if (!is_int_value(idx) || idx.number < 0 || idx.number >= static_cast<double>(nv)) {
            add_error(r, idx_path(path + ".vertex_indices", i), "vertex index out of range");
            valid = false;
            return false;
        }
    }
    return true;
}

bool validate_seams(const json::Value& doc, ValidationResult& r,
                    const std::map<std::string, const json::Value*>& piece_map,
                    const std::set<std::string>& fabric_ids) {
    (void)fabric_ids;
    const json::Value* seams = doc.find("seams");
    if (!seams) return true;
    if (!seams->is_array()) {
        add_error(r, "$.seams", "seams must be an array");
        return false;
    }
    bool ok = true;
    std::set<std::string> ids;
    for (size_t i = 0; i < seams->array.size(); ++i) {
        const json::Value& seam = seams->array[i];
        const std::string p = idx_path("$.seams", i);
        if (!seam.is_object()) {
            add_error(r, p, "seam must be an object");
            ok = false;
            continue;
        }
        std::string id;
        if (!get_required_string(seam, "seam_id", p, r, id)) {
            ok = false;
        } else if (!ids.insert(id).second) {
            add_error(r, p + ".seam_id", "duplicate seam_id");
            ok = false;
        }
        std::string type;
        if (!get_required_string(seam, "type", p, r, type)) {
            ok = false;
        } else if (type != "edge" && type != "multi_segment" && type != "local") {
            add_error(r, p + ".type", "must be edge | multi_segment | local");
            ok = false;
        }
        long long segs = 0;
        bool present = false;
        if (!get_int_range(seam, "segments", p, r, 1, 100000, true, segs, present)) ok = false;
        double stiffness = 1.0;
        if (seam.contains("stiffness") &&
            !get_number_range(seam, "stiffness", p, r, 0.0, 1.0, false, stiffness, present))
            ok = false;
        double compliance = 1e-6;
        if (seam.contains("compliance") &&
            !get_number_range(seam, "compliance", p, r, 0.0, 1.0, false, compliance, present))
            ok = false;
        double rest_len = 0.0;
        bool has_rest = seam.contains("rest_length_m");
        if (has_rest && !get_number_range(seam, "rest_length_m", p, r, 1e-9, 1e6, false, rest_len, present))
            ok = false;
        if (const json::Value* np = seam.find("notch_pairs")) {
            if (!np->is_array()) {
                add_error(r, p + ".notch_pairs", "notch_pairs must be an array");
                ok = false;
            } else {
                for (size_t k = 0; k < np->array.size(); ++k) {
                    const json::Value& pair = np->array[k];
                    if (!pair.is_array() || pair.array.size() != 2 || !pair.array[0].is_string() ||
                        !pair.array[1].is_string()) {
                        add_error(r, idx_path(p + ".notch_pairs", k), "notch pair must be [id_a, id_b]");
                        ok = false;
                    }
                }
            }
        }
        const char* side_names[2] = {"side_a", "side_b"};
        double side_lengths[2] = {0.0, 0.0};
        bool have_lengths[2] = {false, false};
        for (int si = 0; si < 2; ++si) {
            const json::Value* side = seam.find(side_names[si]);
            const std::string sp = p + "." + side_names[si];
            if (!side || !side->is_object()) {
                add_error(r, sp, "required side object");
                ok = false;
                continue;
            }
            std::string piece_id, loop_id;
            if (!get_required_string(*side, "piece_id", sp, r, piece_id)) {
                ok = false;
                continue;
            }
            if (!get_required_string(*side, "loop_id", sp, r, loop_id)) ok = false;
            auto it = piece_map.find(piece_id);
            if (it == piece_map.end()) {
                add_error(r, sp + ".piece_id", "unknown piece_id: " + piece_id);
                ok = false;
                continue;
            }
            if (const json::Value* pr = side->find("param_range")) {
                if (!pr->is_array() || pr->array.size() != 2 || !finite_num(pr->array[0]) ||
                    !finite_num(pr->array[1]) || pr->array[0].number < 0.0 ||
                    pr->array[1].number > 1.0 || pr->array[0].number >= pr->array[1].number) {
                    add_error(r, sp + ".param_range", "must be [start, end] with 0 <= start < end <= 1");
                    ok = false;
                }
            }
            bool valid = true;
            side_vertex_indices_valid(*side, *it->second, sp, r, valid);
            if (!valid) ok = false;
            // If the piece has a mesh, verify loop_id exists and compute loop length
            // for rest-length consistency warnings.
            if (const json::Value* mesh = it->second->find("mesh")) {
                if (mesh->is_object() && mesh->contains("boundary_loops")) {
                    bool found_loop = false;
                    const json::Value* loops = mesh->find("boundary_loops");
                    if (loops && loops->is_array()) {
                        for (const json::Value& loop : loops->array) {
                            if (loop.is_object() && loop.at("loop_id").is_string() &&
                                loop.at("loop_id").as_string() == loop_id) {
                                found_loop = true;
                                break;
                            }
                        }
                    }
                    if (!found_loop) {
                        add_error(r, sp + ".loop_id", "unknown boundary loop_id in piece mesh: " + loop_id);
                        ok = false;
                    }
                }
                double len = 0.0;
                if (loop_length_from_mesh(*it->second, loop_id, len)) {
                    side_lengths[si] = len;
                    have_lengths[si] = true;
                }
            }
        }
        if (has_rest && have_lengths[0] && have_lengths[1]) {
            const double mean = 0.5 * (side_lengths[0] + side_lengths[1]);
            if (mean > 1e-9 && std::fabs(mean - rest_len) / mean > 0.05) {
                add_warning(r, p + ".rest_length_m",
                            "rest_length_m differs by more than 5% from the mean side length");
            }
        }
    }
    r.seam_count = seams->array.size();
    return ok;
}

bool validate_pins(const json::Value& doc, ValidationResult& r,
                   const std::map<std::string, const json::Value*>& piece_map) {
    const json::Value* pins = doc.find("pins");
    if (!pins) return true;
    if (!pins->is_array()) {
        add_error(r, "$.pins", "pins must be an array");
        return false;
    }
    bool ok = true;
    std::set<std::string> ids;
    for (size_t i = 0; i < pins->array.size(); ++i) {
        const json::Value& pin = pins->array[i];
        const std::string p = idx_path("$.pins", i);
        if (!pin.is_object()) {
            add_error(r, p, "pin must be an object");
            ok = false;
            continue;
        }
        std::string id, piece_id, mode;
        if (!get_required_string(pin, "pin_id", p, r, id)) ok = false;
        else if (!ids.insert(id).second) {
            add_error(r, p + ".pin_id", "duplicate pin_id");
            ok = false;
        }
        if (!get_required_string(pin, "piece_id", p, r, piece_id)) {
            ok = false;
        } else {
            auto it = piece_map.find(piece_id);
            if (it == piece_map.end()) {
                add_error(r, p + ".piece_id", "unknown piece_id: " + piece_id);
                ok = false;
            }
        }
        if (!get_required_string(pin, "mode", p, r, mode)) {
            ok = false;
        } else if (mode != "fixed" && mode != "soft") {
            add_error(r, p + ".mode", "must be fixed | soft");
            ok = false;
        }
        const json::Value* vidx = pin.find("vertex_indices");
        if (!vidx || !vidx->is_array() || vidx->array.empty()) {
            add_error(r, p + ".vertex_indices", "required non-empty array of vertex indices");
            ok = false;
        } else {
            const json::Value* piece = piece_map.count(piece_id) ? piece_map.at(piece_id) : nullptr;
            const json::Value* mesh = piece ? piece->find("mesh") : nullptr;
            const json::Value* verts = (mesh && mesh->is_object()) ? mesh->find("vertices_rest") : nullptr;
            const size_t nv = (verts && verts->is_array()) ? verts->array.size() : 0;
            for (size_t k = 0; k < vidx->array.size(); ++k) {
                const json::Value& idx = vidx->array[k];
                if (!is_int_value(idx) || idx.number < 0 ||
                    (verts && idx.number >= static_cast<double>(nv))) {
                    add_error(r, idx_path(p + ".vertex_indices", k), "vertex index out of range");
                    ok = false;
                    break;
                }
            }
            if (mode == "soft" && pin.contains("weights")) {
                const json::Value* w = pin.find("weights");
                if (!w->is_array() || w->array.size() != vidx->array.size()) {
                    add_error(r, p + ".weights", "weights length must equal vertex_indices length");
                    ok = false;
                } else {
                    for (size_t k = 0; k < w->array.size(); ++k) {
                        if (!finite_num(w->array[k]) || w->array[k].number < 0.0 ||
                            w->array[k].number > 1.0) {
                            add_error(r, idx_path(p + ".weights", k), "weight must be in [0, 1]");
                            ok = false;
                            break;
                        }
                    }
                }
            }
        }
        double stiffness = 1.0, radius = 0.0;
        bool present = false;
        if (pin.contains("stiffness") &&
            !get_number_range(pin, "stiffness", p, r, 0.0, 1.0, false, stiffness, present))
            ok = false;
        if (pin.contains("radius_m") &&
            !get_number_range(pin, "radius_m", p, r, 0.0, 10.0, false, radius, present))
            ok = false;
    }
    r.pin_count = pins->array.size();
    return ok;
}

bool validate_simulation(const json::Value& doc, ValidationResult& r) {
    const json::Value* sim = doc.find("simulation");
    if (!sim || !sim->is_object()) {
        add_error(r, "$.simulation", "required simulation object");
        return false;
    }
    bool ok = true;
    const std::string p = "$.simulation";
    std::string backend;
    if (!get_required_string(*sim, "backend", p, r, backend)) {
        ok = false;
    } else if (backend != "auto" && backend != "cpu" && backend != "opencl" && backend != "cuda") {
        add_error(r, p + ".backend", "must be auto | cpu | opencl | cuda");
        ok = false;
    }
    double val = 0.0;
    bool present = false;
    if (!get_number_range(*sim, "dt", p, r, 1e-6, 0.1, true, val, present)) ok = false;
    long long iv = 0;
    if (!get_int_range(*sim, "substeps", p, r, 1, 64, true, iv, present)) ok = false;
    if (!get_int_range(*sim, "iterations", p, r, 1, 64, true, iv, present)) ok = false;
    const json::Value* g = sim->find("gravity");
    if (!g || !g->is_array() || g->array.size() != 3 || !finite_num(g->array[0]) ||
        !finite_num(g->array[1]) || !finite_num(g->array[2])) {
        add_error(r, p + ".gravity", "required [gx, gy, gz] finite numbers (document Z-up)");
        ok = false;
    }
    if (!get_number_range(*sim, "damping", p, r, 0.0, 0.999999, true, val, present)) ok = false;
    bool b = false;
    if (!get_bool_field(*sim, "self_collision", p, r, true, b, present)) ok = false;
    if (!get_number_range(*sim, "self_thickness_m", p, r, 0.0, 0.1, true, val, present)) ok = false;
    if (!get_int_range(*sim, "collision_iterations", p, r, 1, 16, true, iv, present)) ok = false;
    if (!get_number_range(*sim, "collision_thickness_m", p, r, 0.0, 0.1, true, val, present)) ok = false;
    if (!get_bool_field(*sim, "rollback_on_unstable", p, r, true, b, present)) ok = false;
    if (const json::Value* out = sim->find("output")) {
        if (!out->is_object()) {
            add_error(r, p + ".output", "output must be an object");
            ok = false;
        } else {
            for (const char* key : {"positions", "normals", "velocities", "collision_flags"}) {
                if (out->contains(key) && !out->find(key)->is_bool()) {
                    add_error(r, p + ".output." + key, "must be a boolean");
                    ok = false;
                }
            }
        }
    }
    return ok;
}

}  // namespace

ValidationResult validate_document(const json::Value& doc) {
    ValidationResult r;
    if (!doc.is_object()) {
        add_error(r, "$", "document must be a JSON object");
        return r;
    }
    const json::Value* schema = doc.find("schema");
    if (!schema || !schema->is_string() || schema->as_string() != "csp.garment/v1") {
        add_error(r, "$.schema", "must be 'csp.garment/v1'");
    } else {
        r.schema = schema->as_string();
    }
    std::string garment_id, name, mode;
    if (!get_required_string(doc, "garment_id", "$", r, garment_id)) {
        // error recorded
    } else {
        r.garment_id = garment_id;
    }
    get_required_string(doc, "name", "$", r, name);
    if (!get_required_string(doc, "mode", "$", r, mode)) {
        // error recorded
    } else if (mode != "pro" && mode != "quick") {
        add_error(r, "$.mode", "must be pro | quick");
    }
    const json::Value* tv = doc.find("topology_version");
    if (!tv || !is_int_value(*tv) || tv->number < 0.0) {
        add_error(r, "$.topology_version", "required non-negative integer");
    }
    const json::Value* units = doc.find("units");
    if (!units || !units->is_object()) {
        add_error(r, "$.units", "required object {length:'m', mass:'kg', time:'s'}");
    } else {
        for (const auto& kv : {std::pair<const char*, const char*>{"length", "m"}, {"mass", "kg"}, {"time", "s"}}) {
            const json::Value* v = units->find(kv.first);
            if (!v || !v->is_string() || v->as_string() != kv.second) {
                add_error(r, std::string("$.units.") + kv.first, std::string("must be '") + kv.second + "'");
            }
        }
    }
    const json::Value* body = doc.find("body");
    if (!body || !body->is_object()) {
        add_error(r, "$.body", "required body object");
    } else {
        std::string body_id;
        get_required_string(*body, "body_id", "$.body", r, body_id);
        if (const json::Value* meas = body->find("measurements_m")) {
            if (!meas->is_object()) {
                add_error(r, "$.body.measurements_m", "measurements_m must be an object");
            } else {
                for (const auto& kv : meas->object) {
                    if (!finite_num(kv.second) || kv.second.number <= 0.0) {
                        add_error(r, "$.body.measurements_m." + kv.first, "must be a positive finite number");
                    }
                }
            }
        }
        if (const json::Value* cref = body->find("collider_ref")) {
            if (!cref->is_string()) add_error(r, "$.body.collider_ref", "must be a string");
        }
    }
    std::set<std::string> fabric_ids;
    validate_fabrics(doc, r, fabric_ids);
    std::map<std::string, const json::Value*> piece_map;
    validate_pieces(doc, r, piece_map);
    // cross-reference piece.fabric_id after fabrics and pieces are known
    if (const json::Value* pieces = doc.find("pieces"); pieces && pieces->is_array()) {
        for (size_t i = 0; i < pieces->array.size(); ++i) {
            const json::Value& piece = pieces->array[i];
            if (!piece.is_object()) continue;
            const json::Value* fid = piece.find("fabric_id");
            if (fid && fid->is_string() && !fid->as_string().empty() &&
                fabric_ids.find(fid->as_string()) == fabric_ids.end()) {
                add_error(r, idx_path("$.pieces", i) + ".fabric_id",
                          "unknown fabric_id: " + fid->as_string());
            }
        }
    }
    validate_seams(doc, r, piece_map, fabric_ids);
    validate_pins(doc, r, piece_map);
    if (const json::Value* trims = doc.find("trims")) {
        if (!trims->is_array()) {
            add_error(r, "$.trims", "trims must be an array");
        } else {
            std::set<std::string> trim_ids;
            for (size_t i = 0; i < trims->array.size(); ++i) {
                const json::Value& t = trims->array[i];
                const std::string p = idx_path("$.trims", i);
                if (!t.is_object()) {
                    add_error(r, p, "trim must be an object");
                    continue;
                }
                std::string id, type;
                if (!get_required_string(t, "trim_id", p, r, id)) continue;
                if (!trim_ids.insert(id).second) add_error(r, p + ".trim_id", "duplicate trim_id");
                if (!get_required_string(t, "type", p, r, type)) continue;
            }
        }
    }
    validate_simulation(doc, r);
    r.ok = r.errors.empty();
    return r;
}

ValidationResult validate_document_text(const std::string& text) {
    std::string perr;
    auto parsed = json::Value::parse(text, &perr);
    if (!parsed) {
        ValidationResult r;
        add_error(r, "$", "invalid JSON: " + perr);
        return r;
    }
    return validate_document(*parsed);
}

json::Value validation_result_to_json(const ValidationResult& result) {
    json::Value out = json::Value::make_object();
    out["ok"] = result.ok;
    out["schema"] = result.schema;
    out["garment_id"] = result.garment_id;
    out["counts"] = json::Value::make_object();
    out["counts"]["fabrics"] = static_cast<uint64_t>(result.fabric_count);
    out["counts"]["pieces"] = static_cast<uint64_t>(result.piece_count);
    out["counts"]["seams"] = static_cast<uint64_t>(result.seam_count);
    out["counts"]["pins"] = static_cast<uint64_t>(result.pin_count);
    auto issue_array = [](const std::vector<ValidationIssue>& issues) {
        json::Value arr = json::Value::make_array();
        for (const auto& issue : issues) {
            json::Value item = json::Value::make_object();
            item["path"] = issue.path;
            item["message"] = issue.message;
            arr.array.push_back(std::move(item));
        }
        return arr;
    };
    out["errors"] = issue_array(result.errors);
    out["warnings"] = issue_array(result.warnings);
    return out;
}

}  // namespace csp::garment
