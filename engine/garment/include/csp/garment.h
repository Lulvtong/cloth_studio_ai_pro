#pragma once

#include <cstddef>
#include <string>
#include <vector>

#include "csp/json.h"

namespace csp::garment {

struct ValidationIssue {
    std::string path;
    std::string message;
};

struct ValidationResult {
    bool ok = false;
    std::string schema;
    std::string garment_id;
    size_t fabric_count = 0;
    size_t piece_count = 0;
    size_t seam_count = 0;
    size_t pin_count = 0;
    std::vector<ValidationIssue> errors;
    std::vector<ValidationIssue> warnings;
};

// Validate a GarmentDocument v1 against the frozen M1 minimal contract.
// Unknown fields are ignored for forward compatibility (see
// docs/M1_GarmentDocument_v1契约.md). All geometry is validated in SI units.
ValidationResult validate_document(const json::Value& doc);
ValidationResult validate_document_text(const std::string& text);

json::Value validation_result_to_json(const ValidationResult& result);

}  // namespace csp::garment
