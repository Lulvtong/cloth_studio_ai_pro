#include "csp/dxf_spike.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <map>
#include <numeric>
#include <set>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

namespace csp::garment {
namespace {

constexpr double kEps = 1e-10;
constexpr double kPi = 3.14159265358979323846;

struct Pair {
    int code = 0;
    std::string value;
};

std::string trim(const std::string& s) {
    size_t a = 0, b = s.size();
    while (a < b && (s[a] == ' ' || s[a] == '\t' || s[a] == '\r' || s[a] == '\n')) ++a;
    while (b > a && (s[b - 1] == ' ' || s[b - 1] == '\t' || s[b - 1] == '\r' || s[b - 1] == '\n')) --b;
    return s.substr(a, b - a);
}

std::vector<Pair> parse_pairs(const std::string& text) {
    std::vector<std::string> lines;
    std::string cur;
    for (char c : text) {
        if (c == '\n') {
            lines.push_back(cur);
            cur.clear();
        } else if (c != '\r') {
            cur.push_back(c);
        }
    }
    if (!cur.empty()) lines.push_back(cur);
    if (!lines.empty() && lines[0].size() >= 3 && static_cast<unsigned char>(lines[0][0]) == 0xEF &&
        static_cast<unsigned char>(lines[0][1]) == 0xBB && static_cast<unsigned char>(lines[0][2]) == 0xBF) {
        lines[0].erase(0, 3);
    }
    std::vector<Pair> pairs;
    for (size_t i = 0; i + 1 < lines.size(); i += 2) {
        std::string code_s = trim(lines[i]);
        if (code_s.empty()) continue;
        try {
            size_t pos = 0;
            int code = std::stoi(code_s, &pos);
            if (pos != code_s.size()) continue;
            pairs.push_back({code, trim(lines[i + 1])});
        } catch (...) {
            // Ignore malformed group code lines; the next pair keeps alignment.
            continue;
        }
    }
    return pairs;
}

double signed_area(const std::vector<Point2>& p) {
    double s = 0.0;
    for (size_t i = 0; i < p.size(); ++i) {
        const Point2& a = p[i];
        const Point2& b = p[(i + 1) % p.size()];
        s += a.x * b.y - b.x * a.y;
    }
    return 0.5 * s;
}

void make_ccw(std::vector<Point2>& p) {
    if (signed_area(p) < 0.0) std::reverse(p.begin(), p.end());
}

void make_cw(std::vector<Point2>& p) {
    if (signed_area(p) > 0.0) std::reverse(p.begin(), p.end());
}

double cross(const Point2& a, const Point2& b, const Point2& c) {
    return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
}

double dist2(const Point2& a, const Point2& b) {
    const double dx = a.x - b.x, dy = a.y - b.y;
    return dx * dx + dy * dy;
}

bool same_point(const Point2& a, const Point2& b) {
    return std::fabs(a.x - b.x) <= 1e-9 && std::fabs(a.y - b.y) <= 1e-9;
}

bool point_on_segment(const Point2& p, const Point2& a, const Point2& b) {
    if (std::fabs(cross(a, b, p)) > 1e-9) return false;
    return p.x >= std::min(a.x, b.x) - 1e-9 && p.x <= std::max(a.x, b.x) + 1e-9 &&
           p.y >= std::min(a.y, b.y) - 1e-9 && p.y <= std::max(a.y, b.y) + 1e-9;
}

bool segments_intersect(const Point2& a, const Point2& b, const Point2& c, const Point2& d) {
    const double d1 = cross(c, d, a), d2 = cross(c, d, b);
    const double d3 = cross(a, b, c), d4 = cross(a, b, d);
    if (((d1 > 1e-10 && d2 < -1e-10) || (d1 < -1e-10 && d2 > 1e-10)) &&
        ((d3 > 1e-10 && d4 < -1e-10) || (d3 < -1e-10 && d4 > 1e-10))) {
        return true;
    }
    if (std::fabs(d1) <= 1e-10 && point_on_segment(a, c, d)) return true;
    if (std::fabs(d2) <= 1e-10 && point_on_segment(b, c, d)) return true;
    if (std::fabs(d3) <= 1e-10 && point_on_segment(c, a, b)) return true;
    if (std::fabs(d4) <= 1e-10 && point_on_segment(d, a, b)) return true;
    return false;
}

bool segment_hits_edge(const Point2& a, const Point2& b, const Point2& c, const Point2& d) {
    // Ignore intersections at shared endpoint(s).
    if (same_point(a, c) || same_point(a, d) || same_point(b, c) || same_point(b, d)) {
        // If collinear overlap beyond shared point, treat as hit.
        const double area1 = std::fabs(cross(a, b, c));
        const double area2 = std::fabs(cross(a, b, d));
        if (area1 <= 1e-10 && area2 <= 1e-10) {
            const Point2* endpoints[2] = {&c, &d};
            for (const Point2* e : endpoints) {
                if (same_point(*e, a) || same_point(*e, b)) continue;
                if (point_on_segment(*e, a, b)) return true;
            }
        }
        return false;
    }
    return segments_intersect(a, b, c, d);
}

bool point_in_poly(const Point2& p, const std::vector<Point2>& poly, bool* on_boundary = nullptr) {
    bool inside = false;
    const size_t n = poly.size();
    for (size_t i = 0, j = n - 1; i < n; j = i++) {
        const Point2& a = poly[i];
        const Point2& b = poly[j];
        if (point_on_segment(p, a, b)) {
            if (on_boundary) *on_boundary = true;
            return true;
        }
        const bool hit = ((a.y > p.y) != (b.y > p.y)) &&
                         (p.x < (b.x - a.x) * (p.y - a.y) / (b.y - a.y) + a.x);
        if (hit) inside = !inside;
    }
    if (on_boundary) *on_boundary = false;
    return inside;
}

bool point_in_triangle_inclusive(const Point2& p, const Point2& a, const Point2& b, const Point2& c) {
    const double c1 = cross(a, b, p);
    const double c2 = cross(b, c, p);
    const double c3 = cross(c, a, p);
    return c1 >= -1e-9 && c2 >= -1e-9 && c3 >= -1e-9;
}

bool bridge_visible(const std::vector<Point2>& poly, const std::vector<std::vector<Point2>>& remaining_holes,
                    const std::vector<Point2>& current_hole, const Point2& h, const Point2& p) {
    const Point2 mid{0.5 * (h.x + p.x), 0.5 * (h.y + p.y)};
    bool boundary = false;
    if (!point_in_poly(mid, poly, &boundary) || boundary) return false;
    for (const auto& hole : remaining_holes) {
        if (point_in_poly(mid, hole)) return false;
    }
    // Segment h->p must not cross any current polygon edge, the current hole's
    // other edges, or remaining hole edges (except at the bridge endpoint h/p).
    for (size_t i = 0; i < poly.size(); ++i) {
        const Point2& c = poly[i];
        const Point2& d = poly[(i + 1) % poly.size()];
        if (same_point(c, p) || same_point(d, p) || same_point(c, h) || same_point(d, h)) continue;
        if (segments_intersect(h, p, c, d)) return false;
    }
    for (const auto& hole : remaining_holes) {
        for (size_t i = 0; i < hole.size(); ++i) {
            const Point2& c = hole[i];
            const Point2& d = hole[(i + 1) % hole.size()];
            if (same_point(c, h) || same_point(d, h)) continue;
            if (segments_intersect(h, p, c, d)) return false;
        }
    }
    for (size_t i = 0; i < current_hole.size(); ++i) {
        const Point2& c = current_hole[i];
        const Point2& d = current_hole[(i + 1) % current_hole.size()];
        if (same_point(c, h) || same_point(d, h)) continue;
        if (segments_intersect(h, p, c, d)) return false;
    }
    return true;
}

bool bridge_hole(std::vector<Point2>& poly, const std::vector<std::vector<Point2>>& holes, size_t hole_idx,
                 std::string& error) {
    const std::vector<Point2>& hole = holes[hole_idx];
    // Choose the hole vertex with maximum x, then maximum y.
    size_t h_idx = 0;
    for (size_t i = 1; i < hole.size(); ++i) {
        if (hole[i].x > hole[h_idx].x + 1e-12 ||
            (std::fabs(hole[i].x - hole[h_idx].x) <= 1e-12 && hole[i].y > hole[h_idx].y)) {
            h_idx = i;
        }
    }
    std::vector<std::vector<Point2>> remaining;
    for (size_t i = hole_idx + 1; i < holes.size(); ++i) remaining.push_back(holes[i]);
    size_t best_p = poly.size();
    double best_d = 1e300;
    for (size_t i = 0; i < poly.size(); ++i) {
        const Point2& p = poly[i];
        // Skip duplicates of a previously inserted bridge vertex.
        if (i > 0 && same_point(p, poly[i - 1])) continue;
        if (!bridge_visible(poly, remaining, hole, hole[h_idx], p)) continue;
        const double d = dist2(hole[h_idx], p);
        if (d < best_d) {
            best_d = d;
            best_p = i;
        }
    }
    if (best_p == poly.size()) {
        error = "cannot find a visible bridge vertex for hole " + std::to_string(hole_idx);
        return false;
    }
    std::vector<Point2> merged;
    merged.reserve(poly.size() + hole.size() + 2);
    for (size_t i = 0; i <= best_p; ++i) merged.push_back(poly[i]);
    for (size_t k = 0; k < hole.size(); ++k) merged.push_back(hole[(h_idx + k) % hole.size()]);
    merged.push_back(hole[h_idx]);
    merged.push_back(poly[best_p]);
    for (size_t i = best_p + 1; i < poly.size(); ++i) merged.push_back(poly[i]);
    poly.swap(merged);
    return true;
}

double triangle_area(const Point2& a, const Point2& b, const Point2& c) {
    return 0.5 * cross(a, b, c);
}

double incircle_det(const Point2& a, const Point2& b, const Point2& c, const Point2& d) {
    // Positive when d is strictly inside the circumcircle of CCW triangle abc.
    const double ax = a.x - d.x, ay = a.y - d.y;
    const double bx = b.x - d.x, by = b.y - d.y;
    const double cx = c.x - d.x, cy = c.y - d.y;
    const double a2 = ax * ax + ay * ay;
    const double b2 = bx * bx + by * by;
    const double c2 = cx * cx + cy * cy;
    return a2 * (bx * cy - by * cx) - b2 * (ax * cy - ay * cx) + c2 * (ax * by - ay * bx);
}

}  // namespace

DxfParseResult parse_dxf_subset(const std::string& text) {
    DxfParseResult r;
    const std::vector<Pair> pairs = parse_pairs(text);
    if (pairs.empty()) {
        r.error = "empty or malformed ASCII DXF (no group code pairs)";
        return r;
    }
    // Header: $INSUNITS (group 70) -> metres.
    for (size_t i = 0; i + 1 < pairs.size(); ++i) {
        if (pairs[i].code == 9 && pairs[i].value == "$INSUNITS") {
            for (size_t j = i + 1; j < pairs.size() && pairs[j].code != 0 && pairs[j].code != 9; ++j) {
                if (pairs[j].code == 70) {
                    int unit = 0;
                    try { unit = std::stoi(pairs[j].value); } catch (...) { unit = 0; }
                    switch (unit) {
                        case 1: r.unit_scale_to_m = 0.0254; r.units_found = true; break;   // inch
                        case 2: r.unit_scale_to_m = 0.3048; r.units_found = true; break;   // foot
                        case 4: r.unit_scale_to_m = 0.001; r.units_found = true; break;    // millimetre
                        case 5: r.unit_scale_to_m = 0.01; r.units_found = true; break;     // centimetre
                        case 6: r.unit_scale_to_m = 1.0; r.units_found = true; break;      // metre
                        default: r.unit_scale_to_m = 0.001; r.units_found = false; break;  // unitless -> mm
                    }
                    if (!r.units_found) {
                        r.warnings.push_back("INSUNITS missing or 0; assumed millimetres for AAMA/ASTM pattern DXF");
                    }
                    break;
                }
            }
            break;
        }
    }
    const double scale = r.unit_scale_to_m;

    struct RawContour {
        std::string layer;
        bool closed = false;
        std::vector<Point2> pts;
    };
    struct RawPoint {
        std::string layer;
        Point2 p;
    };
    std::vector<RawContour> contours;
    std::vector<RawPoint> points;
    std::set<std::string> warned_entities;

    // Locate ENTITIES section.
    size_t i = 0;
    bool in_entities = false;
    while (i < pairs.size()) {
        const Pair& p = pairs[i];
        if (p.code == 0 && p.value == "SECTION" && i + 1 < pairs.size() && pairs[i + 1].code == 2) {
            in_entities = (pairs[i + 1].value == "ENTITIES");
            i += 2;
            continue;
        }
        if (p.code == 0 && p.value == "ENDSEC") {
            in_entities = false;
            ++i;
            continue;
        }
        if (!in_entities || p.code != 0) {
            ++i;
            continue;
        }
        const std::string type = p.value;
        size_t j = i + 1;
        while (j < pairs.size() && pairs[j].code != 0) ++j;
        auto get_layer = [&]() {
            for (size_t k = i + 1; k < j; ++k) {
                if (pairs[k].code == 8) return pairs[k].value;
            }
            return std::string("0");
        };
        if (type == "LWPOLYLINE") {
            RawContour c;
            c.layer = get_layer();
            int flags = 0;
            bool have_x = false;
            double x = 0.0;
            bool bulge_warned = false;
            for (size_t k = i + 1; k < j; ++k) {
                const Pair& q = pairs[k];
                if (q.code == 70) { try { flags = std::stoi(q.value); } catch (...) {} }
                else if (q.code == 10) { try { x = std::stod(q.value); have_x = true; } catch (...) { have_x = false; } }
                else if (q.code == 20 && have_x) {
                    try { c.pts.push_back({x * scale, std::stod(q.value) * scale}); } catch (...) {}
                    have_x = false;
                } else if (q.code == 42 && !bulge_warned) {
                    try { if (std::fabs(std::stod(q.value)) > 1e-9) {
                        r.warnings.push_back("bulge (arc segment) ignored; straight segment used (LWPOLYLINE layer " + c.layer + ")");
                        bulge_warned = true;
                    } } catch (...) {}
                }
            }
            c.closed = (flags & 1) != 0;
            r.raw_contours += 1;
            contours.push_back(std::move(c));
        } else if (type == "POLYLINE") {
            RawContour c;
            c.layer = get_layer();
            int flags = 0;
            for (size_t k = i + 1; k < j; ++k) {
                if (pairs[k].code == 70) { try { flags = std::stoi(pairs[k].value); } catch (...) {} }
            }
            c.closed = (flags & 1) != 0;
            i = j;
            // Read following VERTEX entities until SEQEND.
            while (i < pairs.size()) {
                while (i < pairs.size() && pairs[i].code != 0) ++i;
                if (i >= pairs.size()) break;
                const std::string et = pairs[i].value;
                if (et == "SEQEND") {
                    size_t k = i + 1;
                    while (k < pairs.size() && pairs[k].code != 0) ++k;
                    i = k;
                    break;
                }
                if (et != "VERTEX") {
                    size_t k = i + 1;
                    while (k < pairs.size() && pairs[k].code != 0) ++k;
                    i = k;
                    continue;
                }
                size_t k = i + 1;
                bool have_x = false;
                double x = 0.0, y = 0.0;
                while (k < pairs.size() && pairs[k].code != 0) {
                    if (pairs[k].code == 10) { try { x = std::stod(pairs[k].value); have_x = true; } catch (...) {} }
                    else if (pairs[k].code == 20 && have_x) {
                        try { y = std::stod(pairs[k].value); c.pts.push_back({x * scale, y * scale}); } catch (...) {}
                    }
                    ++k;
                }
                i = k;
            }
            r.raw_contours += 1;
            contours.push_back(std::move(c));
            continue;
        } else if (type == "LINE") {
            RawContour c;
            c.layer = get_layer();
            c.closed = false;
            double x0 = 0, y0 = 0, x1 = 0, y1 = 0;
            bool h0 = false, h1 = false;
            for (size_t k = i + 1; k < j; ++k) {
                const Pair& q = pairs[k];
                try {
                    if (q.code == 10) { x0 = std::stod(q.value); h0 = true; }
                    else if (q.code == 20) y0 = std::stod(q.value);
                    else if (q.code == 11) { x1 = std::stod(q.value); h1 = true; }
                    else if (q.code == 21) y1 = std::stod(q.value);
                } catch (...) {}
            }
            if (h0 && h1) c.pts = {{x0 * scale, y0 * scale}, {x1 * scale, y1 * scale}};
            r.raw_contours += 1;
            contours.push_back(std::move(c));
        } else if (type == "POINT") {
            RawPoint rp;
            rp.layer = get_layer();
            double x = 0, y = 0;
            for (size_t k = i + 1; k < j; ++k) {
                try {
                    if (pairs[k].code == 10) x = std::stod(pairs[k].value);
                    else if (pairs[k].code == 20) y = std::stod(pairs[k].value);
                } catch (...) {}
            }
            rp.p = {x * scale, y * scale};
            points.push_back(rp);
        } else if (type != "SEQEND") {
            ++r.ignored_entities;
            if (warned_entities.insert(type).second) {
                r.warnings.push_back("unsupported DXF entity '" + type + "' ignored in M1 spike subset");
            }
        }
        i = j;
    }

    // Layer 1: each closed contour is one pattern piece outline.
    for (const auto& c : contours) {
        if (c.layer != "1") continue;
        if (!c.closed || c.pts.size() < 3) {
            r.error = "layer 1 piece boundary must be a closed polyline with >= 3 points";
            return r;
        }
        DxfPiece piece;
        piece.piece_id = "piece_" + std::to_string(r.pieces.size() + 1);
        piece.outline = c.pts;
        make_ccw(piece.outline);
        r.pieces.push_back(std::move(piece));
    }
    if (r.pieces.empty()) {
        r.error = "no closed piece boundary found on layer 1";
        return r;
    }

    auto find_piece = [&](const Point2& p) -> int {
        int best = -1;
        double best_area = 1e300;
        for (size_t k = 0; k < r.pieces.size(); ++k) {
            if (point_in_poly(p, r.pieces[k].outline)) {
                const double a = std::fabs(signed_area(r.pieces[k].outline));
                if (a < best_area) {
                    best_area = a;
                    best = static_cast<int>(k);
                }
            }
        }
        return best;
    };

    // Layer 11: cutouts (holes). Layer 7: grain lines. Layer 8: internal lines.
    // Layer 14: sew lines.
    for (const auto& c : contours) {
        if (c.layer == "1" || c.pts.size() < 2) continue;
        const int pi = find_piece(c.pts.front());
        if (pi < 0) {
            if (c.layer == "11" || c.layer == "7" || c.layer == "8" || c.layer == "14") {
                r.warnings.push_back("contour on layer " + c.layer + " is outside any layer-1 piece; ignored");
            }
            continue;
        }
        DxfPiece& piece = r.pieces[static_cast<size_t>(pi)];
        if (c.layer == "11") {
            if (!c.closed) {
                r.warnings.push_back("layer 11 cutout is not closed; ignored");
                continue;
            }
            std::vector<Point2> hole = c.pts;
            make_cw(hole);
            piece.holes.push_back(std::move(hole));
        } else if (c.layer == "7") {
            piece.grainlines.push_back(c.pts);
        } else if (c.layer == "8") {
            piece.internal_lines.push_back(c.pts);
        } else if (c.layer == "14") {
            piece.sew_lines.push_back(c.pts);
        } else {
            r.warnings.push_back("contour on unsupported layer '" + c.layer + "' ignored");
        }
    }
    for (const auto& pt : points) {
        if (pt.layer == "4" || pt.layer == "80" || pt.layer == "81" || pt.layer == "82" ||
            pt.layer == "83") {
            const int pi = find_piece(pt.p);
            if (pi >= 0) r.pieces[static_cast<size_t>(pi)].notches.push_back(pt.p);
        }
    }
    r.ok = true;
    return r;
}

TriangulationResult triangulate_polygon_with_holes(
    const std::vector<Point2>& outline_in, const std::vector<std::vector<Point2>>& holes_in) {
    TriangulationResult r;
    if (outline_in.size() < 3) {
        r.error = "outline needs at least 3 vertices";
        return r;
    }
    std::vector<Point2> outline = outline_in;
    make_ccw(outline);
    std::vector<std::vector<Point2>> holes;
    for (auto h : holes_in) {
        if (h.size() < 3) {
            r.error = "hole needs at least 3 vertices";
            return r;
        }
        make_cw(h);
        holes.push_back(std::move(h));
    }
    r.area_expected_m2 = signed_area(outline);
    for (const auto& h : holes) r.area_expected_m2 += signed_area(h);
    if (r.area_expected_m2 <= kEps) {
        r.error = "polygon net area must be positive";
        return r;
    }

    // Bridge holes into the outer ring one at a time. Multiple holes are processed
    // in the order given (fixtures list holes small-first; visibility is checked
    // against all remaining holes).
    std::vector<Point2> poly = outline;
    for (size_t hi = 0; hi < holes.size(); ++hi) {
        if (!bridge_hole(poly, holes, hi, r.error)) return r;
    }
    const std::vector<Point2>& verts = poly;
    const size_t n = verts.size();

    // Ear clipping on the weakly-simple polygon (bridge duplicates included).
    std::vector<size_t> idx(n);
    std::iota(idx.begin(), idx.end(), 0);
    int guard = 0;
    while (idx.size() > 3) {
        if (++guard > 200000) {
            r.error = "ear clipping exceeded iteration limit";
            return r;
        }
        bool clipped = false;
        const size_t m = idx.size();
        for (size_t k = 0; k < m; ++k) {
            const size_t ia = idx[(k + m - 1) % m];
            const size_t ib = idx[k];
            const size_t ic = idx[(k + 1) % m];
            const Point2& a = verts[ia];
            const Point2& b = verts[ib];
            const Point2& c = verts[ic];
            if (cross(a, b, c) <= 1e-14) continue;
            bool contains = false;
            for (size_t j = 0; j < m; ++j) {
                const size_t iq = idx[j];
                if (iq == ia || iq == ib || iq == ic) continue;
                const Point2& q = verts[iq];
                if (same_point(q, a) || same_point(q, b) || same_point(q, c)) continue;
                if (point_in_triangle_inclusive(q, a, b, c)) {
                    contains = true;
                    break;
                }
            }
            if (contains) continue;
            r.triangles.push_back(static_cast<uint32_t>(ia));
            r.triangles.push_back(static_cast<uint32_t>(ib));
            r.triangles.push_back(static_cast<uint32_t>(ic));
            idx.erase(idx.begin() + static_cast<long>(k));
            clipped = true;
            break;
        }
        if (!clipped) {
            // Remove a degenerate/collinear vertex if present; otherwise fail.
            bool removed = false;
            for (size_t k = 0; k < idx.size(); ++k) {
                const size_t ia = idx[(k + idx.size() - 1) % idx.size()];
                const size_t ib = idx[k];
                const size_t ic = idx[(k + 1) % idx.size()];
                if (std::fabs(cross(verts[ia], verts[ib], verts[ic])) <= 1e-12) {
                    idx.erase(idx.begin() + static_cast<long>(k));
                    removed = true;
                    break;
                }
            }
            if (!removed) {
                r.error = "ear clipping failed (non-simple or overly degenerate polygon)";
                return r;
            }
        }
    }
    if (idx.size() == 3) {
        const double a = triangle_area(verts[idx[0]], verts[idx[1]], verts[idx[2]]);
        if (a > 1e-14) {
            r.triangles.push_back(static_cast<uint32_t>(idx[0]));
            r.triangles.push_back(static_cast<uint32_t>(idx[1]));
            r.triangles.push_back(static_cast<uint32_t>(idx[2]));
        }
    }
    if (r.triangles.size() < 3) {
        r.error = "triangulation produced no triangles";
        return r;
    }

    // Lawson flips on interior (non-boundary) edges.
    std::set<std::pair<uint32_t, uint32_t>> boundary;
    auto edge_key = [](uint32_t a, uint32_t b) {
        return a < b ? std::make_pair(a, b) : std::make_pair(b, a);
    };
    for (size_t k = 0; k < n; ++k) boundary.insert(edge_key(static_cast<uint32_t>(k), static_cast<uint32_t>((k + 1) % n)));
    const int max_flips = 10000;
    for (int iter = 0; iter < max_flips; ++iter) {
        std::map<std::pair<uint32_t, uint32_t>, std::vector<size_t>> edge_tris;
        const size_t nt = r.triangles.size() / 3;
        for (size_t t = 0; t < nt; ++t) {
            for (int e = 0; e < 3; ++e) {
                const uint32_t a = r.triangles[t * 3 + static_cast<size_t>(e)];
                const uint32_t b = r.triangles[t * 3 + static_cast<size_t>((e + 1) % 3)];
                edge_tris[edge_key(a, b)].push_back(t);
            }
        }
        bool flipped = false;
        for (const auto& kv : edge_tris) {
            if (kv.second.size() != 2) continue;
            if (boundary.count(kv.first)) continue;
            const size_t t1 = kv.second[0], t2 = kv.second[1];
            uint32_t a = 0, b = 0, c = 0, d = 0;
            // Extract shared edge in CCW order from tri1: (a,b,c) CCW.
            for (int e = 0; e < 3; ++e) {
                const uint32_t p0 = r.triangles[t1 * 3 + static_cast<size_t>(e)];
                const uint32_t p1 = r.triangles[t1 * 3 + static_cast<size_t>((e + 1) % 3)];
                const uint32_t p2 = r.triangles[t1 * 3 + static_cast<size_t>((e + 2) % 3)];
                if (edge_key(p0, p1) == kv.first) {
                    a = p0;
                    b = p1;
                    c = p2;
                    break;
                }
            }
            // Extract opposite vertex d from tri2.
            for (int e = 0; e < 3; ++e) {
                const uint32_t w = r.triangles[t2 * 3 + static_cast<size_t>(e)];
                if (w != a && w != b) d = w;
            }
            if (a == b || c == d) continue;
            if (c == 0 && d == 0) continue;
            const Point2& pa = verts[a];
            const Point2& pb = verts[b];
            const Point2& pc = verts[c];
            const Point2& pd = verts[d];
            // Check convex quad orientation: new triangles (a,d,c) and (d,b,c) CCW.
            if (cross(pa, pd, pc) <= 1e-14 || cross(pd, pb, pc) <= 1e-14) continue;
            if (incircle_det(pa, pb, pc, pd) <= 1e-12) continue;
            // Replace t1 with (a,d,c), t2 with (d,b,c).
            r.triangles[t1 * 3 + 0] = a;
            r.triangles[t1 * 3 + 1] = d;
            r.triangles[t1 * 3 + 2] = c;
            r.triangles[t2 * 3 + 0] = d;
            r.triangles[t2 * 3 + 1] = b;
            r.triangles[t2 * 3 + 2] = c;
            r.flips += 1;
            flipped = true;
            break;
        }
        if (!flipped) break;
    }

    // Metrics and validation.
    r.area_triangulated_m2 = 0.0;
    r.min_angle_deg = 180.0;
    const size_t nt = r.triangles.size() / 3;
    for (size_t t = 0; t < nt; ++t) {
        const Point2& a = verts[r.triangles[t * 3 + 0]];
        const Point2& b = verts[r.triangles[t * 3 + 1]];
        const Point2& c = verts[r.triangles[t * 3 + 2]];
        const double ta = triangle_area(a, b, c);
        if (ta <= 1e-14) {
            r.error = "triangulation contains a degenerate or inverted triangle";
            return r;
        }
        r.area_triangulated_m2 += ta;
        const double la = std::sqrt(dist2(b, c));
        const double lb = std::sqrt(dist2(c, a));
        const double lc = std::sqrt(dist2(a, b));
        if (la <= 1e-15 || lb <= 1e-15 || lc <= 1e-15) continue;
        auto angle_deg = [](double opp, double x, double y) {
            double cosv = (x * x + y * y - opp * opp) / (2.0 * x * y);
            cosv = std::max(-1.0, std::min(1.0, cosv));
            return std::acos(cosv) * 180.0 / kPi;
        };
        r.min_angle_deg = std::min({r.min_angle_deg, angle_deg(la, lb, lc), angle_deg(lb, lc, la),
                                    angle_deg(lc, la, lb)});
    }
    r.area_error_m2 = std::fabs(r.area_triangulated_m2 - r.area_expected_m2);
    if (r.area_error_m2 > 1e-6 * std::max(1.0, std::fabs(r.area_expected_m2))) {
        r.error = "triangulated area does not match polygon area";
        return r;
    }
    // Check unconstrained interior edges for Delaunay violations.
    {
        std::map<std::pair<uint32_t, uint32_t>, std::vector<size_t>> edge_tris;
        for (size_t t = 0; t < nt; ++t) {
            for (int e = 0; e < 3; ++e) {
                const uint32_t a = r.triangles[t * 3 + static_cast<size_t>(e)];
                const uint32_t b = r.triangles[t * 3 + static_cast<size_t>((e + 1) % 3)];
                edge_tris[edge_key(a, b)].push_back(t);
            }
        }
        bool delaunay_ok = true;
        for (const auto& kv : edge_tris) {
            if (kv.second.size() != 2 || boundary.count(kv.first)) continue;
            const size_t t1 = kv.second[0], t2 = kv.second[1];
            uint32_t a = 0, b = 0, c = 0, d = 0;
            for (int e = 0; e < 3; ++e) {
                const uint32_t p0 = r.triangles[t1 * 3 + static_cast<size_t>(e)];
                const uint32_t p1 = r.triangles[t1 * 3 + static_cast<size_t>((e + 1) % 3)];
                const uint32_t p2 = r.triangles[t1 * 3 + static_cast<size_t>((e + 2) % 3)];
                if (edge_key(p0, p1) == kv.first) {
                    a = p0;
                    b = p1;
                    c = p2;
                    break;
                }
            }
            for (int e = 0; e < 3; ++e) {
                const uint32_t w = r.triangles[t2 * 3 + static_cast<size_t>(e)];
                if (w != a && w != b) d = w;
            }
            if (a != b && c != 0 && d != 0 && c != d) {
                if (incircle_det(verts[a], verts[b], verts[c], verts[d]) > 1e-10) delaunay_ok = false;
            }
        }
        r.unconstrained_delaunay_ok = delaunay_ok;
    }
    r.vertices = poly;
    r.ok = true;
    return r;
}

json::Value dxf_spike_to_json(const DxfParseResult& parsed, bool include_geometry) {
    json::Value out = json::Value::make_object();
    out["ok"] = parsed.ok;
    out["error"] = parsed.error;
    out["units_found"] = parsed.units_found;
    out["unit_scale_to_m"] = parsed.unit_scale_to_m;
    out["raw_contours"] = static_cast<uint64_t>(parsed.raw_contours);
    out["ignored_entities"] = static_cast<uint64_t>(parsed.ignored_entities);
    json::Value warnings = json::Value::make_array();
    for (const auto& w : parsed.warnings) warnings.array.emplace_back(w);
    out["warnings"] = std::move(warnings);
    json::Value pieces = json::Value::make_array();
    bool all_tri_ok = parsed.ok;
    auto point_to_json = [](const Point2& p) {
        json::Value a = json::Value::make_array();
        a.array.emplace_back(p.x);
        a.array.emplace_back(p.y);
        return a;
    };
    for (const auto& piece : parsed.pieces) {
        json::Value pj = json::Value::make_object();
        pj["piece_id"] = piece.piece_id;
        pj["outline_point_count"] = static_cast<uint64_t>(piece.outline.size());
        pj["hole_count"] = static_cast<uint64_t>(piece.holes.size());
        pj["grainline_count"] = static_cast<uint64_t>(piece.grainlines.size());
        pj["internal_line_count"] = static_cast<uint64_t>(piece.internal_lines.size());
        pj["sew_line_count"] = static_cast<uint64_t>(piece.sew_lines.size());
        pj["notch_count"] = static_cast<uint64_t>(piece.notches.size());
        json::Value holes = json::Value::make_array();
        for (const auto& h : piece.holes) {
            json::Value hj = json::Value::make_object();
            hj["point_count"] = static_cast<uint64_t>(h.size());
            if (include_geometry) {
                json::Value pts = json::Value::make_array();
                for (const auto& pt : h) pts.array.push_back(point_to_json(pt));
                hj["points"] = std::move(pts);
            }
            holes.array.push_back(std::move(hj));
        }
        pj["holes"] = std::move(holes);
        if (include_geometry) {
            json::Value outline = json::Value::make_array();
            for (const auto& pt : piece.outline) outline.array.push_back(point_to_json(pt));
            pj["outline"] = std::move(outline);
            json::Value notches = json::Value::make_array();
            for (const auto& pt : piece.notches) notches.array.push_back(point_to_json(pt));
            pj["notches"] = std::move(notches);
        }
        const TriangulationResult tri = triangulate_polygon_with_holes(piece.outline, piece.holes);
        if (!tri.ok) all_tri_ok = false;
        json::Value tj = json::Value::make_object();
        tj["ok"] = tri.ok;
        tj["error"] = tri.error;
        tj["vertex_count"] = static_cast<uint64_t>(tri.vertices.size());
        tj["triangle_count"] = static_cast<uint64_t>(tri.triangles.size() / 3);
        tj["area_expected_m2"] = tri.area_expected_m2;
        tj["area_triangulated_m2"] = tri.area_triangulated_m2;
        tj["area_error_m2"] = tri.area_error_m2;
        tj["min_angle_deg"] = tri.min_angle_deg;
        tj["flips"] = tri.flips;
        tj["unconstrained_delaunay_ok"] = tri.unconstrained_delaunay_ok;
        if (include_geometry) {
            json::Value verts = json::Value::make_array();
            for (const auto& pt : tri.vertices) verts.array.push_back(point_to_json(pt));
            tj["vertices"] = std::move(verts);
            json::Value tris = json::Value::make_array();
            for (uint32_t idx : tri.triangles) tris.array.emplace_back(static_cast<uint64_t>(idx));
            tj["triangles"] = std::move(tris);
        }
        pj["triangulation"] = std::move(tj);
        pieces.array.push_back(std::move(pj));
    }
    out["pieces"] = std::move(pieces);
    out["triangulation_ok"] = all_tri_ok;
    return out;
}

}  // namespace csp::garment
