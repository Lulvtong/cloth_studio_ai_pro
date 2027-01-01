#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

#include "csp/json.h"

namespace csp::garment {

struct Point2 {
    double x = 0.0;
    double y = 0.0;
};

struct DxfPiece {
    std::string piece_id;
    std::vector<Point2> outline;                  // CCW, metres
    std::vector<std::vector<Point2>> holes;       // each CW, metres
    std::vector<std::vector<Point2>> grainlines;  // layer 7 (open polylines)
    std::vector<std::vector<Point2>> internal_lines;  // layer 8
    std::vector<std::vector<Point2>> sew_lines;   // layer 14
    std::vector<Point2> notches;                  // layer 4/80-83 POINTs
};

struct DxfParseResult {
    bool ok = false;
    std::string error;
    bool units_found = false;
    double unit_scale_to_m = 0.001;  // default mm when $INSUNITS is missing/0
    size_t raw_contours = 0;
    size_t ignored_entities = 0;
    std::vector<std::string> warnings;
    std::vector<DxfPiece> pieces;
};

struct TriangulationResult {
    bool ok = false;
    std::string error;
    std::vector<Point2> vertices;  // includes bridge duplicates; indices in triangles refer to this array
    std::vector<uint32_t> triangles;
    double area_expected_m2 = 0.0;
    double area_triangulated_m2 = 0.0;
    double area_error_m2 = 0.0;
    double min_angle_deg = 0.0;
    int flips = 0;
    bool unconstrained_delaunay_ok = false;
};

// M1 technical-selection spike: ASCII DXF subset (flat ENTITIES section,
// LWPOLYLINE / POLYLINE+VERTEX+SEQEND / LINE / POINT) with AAMA/ASTM layers
// 1 (outline), 11 (cutouts), 7 (grainline), 4/80-83 (notches), 8 (internal
// lines), 14 (sew line) and $INSUNITS. BLOCK/INSERT, bulges and arcs are not
// supported; ignored entities are reported in warnings.
DxfParseResult parse_dxf_subset(const std::string& text);

// Self-contained spike: hole bridging + ear clipping + Lawson flips.
// No third-party geometry code; suitable for simple AAMA-subset patterns,
// not yet a production robust CAD kernel.
TriangulationResult triangulate_polygon_with_holes(
    const std::vector<Point2>& outline, const std::vector<std::vector<Point2>>& holes);

// Serializes parse results plus triangulation checks to JSON for reproducible
// spike evidence (used by `cloth_engine --dxf-spike <file>`).
json::Value dxf_spike_to_json(const DxfParseResult& parsed, bool include_geometry = false);

}  // namespace csp::garment
