#include "csp/json.h"

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <iomanip>
#include <sstream>

namespace csp::json {
namespace {

constexpr int kMaxDepth = 128;

std::string escape_string(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 2);
    out.push_back('"');
    for (unsigned char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned>(c));
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    out.push_back('"');
    return out;
}

void dump_impl(const Value& v, std::string& out, int indent, int level) {
    auto newline = [&](int lvl) {
        if (indent >= 0) {
            out.push_back('\n');
            out.append(static_cast<size_t>(indent * lvl), ' ');
        }
    };
    switch (v.type) {
        case Value::Type::Null: out += "null"; break;
        case Value::Type::Bool: out += v.boolean ? "true" : "false"; break;
        case Value::Type::Number: {
            if (!std::isfinite(v.number)) {
                out += "null";
                break;
            }
            double r = std::round(v.number);
            if (std::fabs(v.number - r) < 1e-12 && std::fabs(v.number) < 1e15) {
                out += std::to_string(static_cast<long long>(r));
            } else {
                std::ostringstream oss;
                oss << std::setprecision(15) << v.number;
                out += oss.str();
            }
            break;
        }
        case Value::Type::String: out += escape_string(v.string); break;
        case Value::Type::Array: {
            out.push_back('[');
            for (size_t i = 0; i < v.array.size(); ++i) {
                if (i) out.push_back(',');
                newline(level + 1);
                dump_impl(v.array[i], out, indent, level + 1);
            }
            if (!v.array.empty()) newline(level);
            out.push_back(']');
            break;
        }
        case Value::Type::Object: {
            out.push_back('{');
            bool first = true;
            for (const auto& [k, val] : v.object) {
                if (!first) out.push_back(',');
                first = false;
                newline(level + 1);
                out += escape_string(k);
                out.push_back(':');
                if (indent >= 0) out.push_back(' ');
                dump_impl(val, out, indent, level + 1);
            }
            if (!v.object.empty()) newline(level);
            out.push_back('}');
            break;
        }
    }
}

struct Parser {
    const std::string& s;
    size_t pos = 0;
    std::string error;

    explicit Parser(const std::string& text) : s(text) {}

    void skip_ws() {
        while (pos < s.size()) {
            char c = s[pos];
            if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
                ++pos;
            } else {
                break;
            }
        }
    }

    bool fail(const std::string& msg) {
        if (error.empty()) {
            error = msg + " at byte " + std::to_string(pos);
        }
        return false;
    }

    static void append_utf8(std::string& out, uint32_t cp) {
        if (cp <= 0x7F) {
            out.push_back(static_cast<char>(cp));
        } else if (cp <= 0x7FF) {
            out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else if (cp <= 0xFFFF) {
            out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else {
            out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        }
    }

    bool parse_hex4(uint32_t& out) {
        if (pos + 4 > s.size()) return fail("truncated unicode escape");
        uint32_t v = 0;
        for (int i = 0; i < 4; ++i) {
            char c = s[pos++];
            v <<= 4;
            if (c >= '0' && c <= '9') v |= static_cast<uint32_t>(c - '0');
            else if (c >= 'a' && c <= 'f') v |= static_cast<uint32_t>(c - 'a' + 10);
            else if (c >= 'A' && c <= 'F') v |= static_cast<uint32_t>(c - 'A' + 10);
            else return fail("invalid unicode escape");
        }
        out = v;
        return true;
    }

    bool parse_string(std::string& out) {
        if (pos >= s.size() || s[pos] != '"') return fail("expected string");
        ++pos;
        out.clear();
        while (pos < s.size()) {
            unsigned char c = static_cast<unsigned char>(s[pos++]);
            if (c == '"') return true;
            if (c < 0x20) return fail("control character in string");
            if (c != '\\') {
                out.push_back(static_cast<char>(c));
                continue;
            }
            if (pos >= s.size()) return fail("truncated escape");
            char e = s[pos++];
            switch (e) {
                case '"': out.push_back('"'); break;
                case '\\': out.push_back('\\'); break;
                case '/': out.push_back('/'); break;
                case 'b': out.push_back('\b'); break;
                case 'f': out.push_back('\f'); break;
                case 'n': out.push_back('\n'); break;
                case 'r': out.push_back('\r'); break;
                case 't': out.push_back('\t'); break;
                case 'u': {
                    uint32_t cp = 0;
                    if (!parse_hex4(cp)) return false;
                    if (cp >= 0xD800 && cp <= 0xDBFF) {
                        if (pos + 2 <= s.size() && s[pos] == '\\' && s[pos + 1] == 'u') {
                            pos += 2;
                            uint32_t low = 0;
                            if (!parse_hex4(low)) return false;
                            if (low < 0xDC00 || low > 0xDFFF) return fail("invalid low surrogate");
                            cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00);
                        } else {
                            return fail("missing low surrogate");
                        }
                    } else if (cp >= 0xDC00 && cp <= 0xDFFF) {
                        return fail("unexpected low surrogate");
                    }
                    append_utf8(out, cp);
                    break;
                }
                default: return fail("invalid escape");
            }
        }
        return fail("unterminated string");
    }

    bool parse_value(Value& out, int depth) {
        if (depth > kMaxDepth) return fail("nesting too deep");
        skip_ws();
        if (pos >= s.size()) return fail("unexpected end of input");
        char c = s[pos];
        if (c == 'n') {
            if (s.compare(pos, 4, "null") == 0) {
                pos += 4;
                out = Value();
                return true;
            }
            return fail("invalid literal");
        }
        if (c == 't') {
            if (s.compare(pos, 4, "true") == 0) {
                pos += 4;
                out = Value(true);
                return true;
            }
            return fail("invalid literal");
        }
        if (c == 'f') {
            if (s.compare(pos, 5, "false") == 0) {
                pos += 5;
                out = Value(false);
                return true;
            }
            return fail("invalid literal");
        }
        if (c == '"') {
            std::string str;
            if (!parse_string(str)) return false;
            out = Value(std::move(str));
            return true;
        }
        if (c == '[') {
            ++pos;
            out = Value::make_array();
            skip_ws();
            if (pos < s.size() && s[pos] == ']') {
                ++pos;
                return true;
            }
            while (true) {
                Value item;
                if (!parse_value(item, depth + 1)) return false;
                out.array.push_back(std::move(item));
                skip_ws();
                if (pos >= s.size()) return fail("unterminated array");
                if (s[pos] == ',') {
                    ++pos;
                    continue;
                }
                if (s[pos] == ']') {
                    ++pos;
                    return true;
                }
                return fail("expected ',' or ']'");
            }
        }
        if (c == '{') {
            ++pos;
            out = Value::make_object();
            skip_ws();
            if (pos < s.size() && s[pos] == '}') {
                ++pos;
                return true;
            }
            while (true) {
                skip_ws();
                std::string key;
                if (!parse_string(key)) return false;
                skip_ws();
                if (pos >= s.size() || s[pos] != ':') return fail("expected ':'");
                ++pos;
                Value val;
                if (!parse_value(val, depth + 1)) return false;
                out.object[std::move(key)] = std::move(val);
                skip_ws();
                if (pos >= s.size()) return fail("unterminated object");
                if (s[pos] == ',') {
                    ++pos;
                    continue;
                }
                if (s[pos] == '}') {
                    ++pos;
                    return true;
                }
                return fail("expected ',' or '}'");
            }
        }
        if (c == '-' || (c >= '0' && c <= '9')) {
            size_t start = pos;
            if (s[pos] == '-') ++pos;
            if (pos >= s.size() || s[pos] < '0' || s[pos] > '9') return fail("invalid number");
            if (s[pos] == '0') {
                ++pos;
            } else {
                while (pos < s.size() && s[pos] >= '0' && s[pos] <= '9') ++pos;
            }
            if (pos < s.size() && s[pos] == '.') {
                ++pos;
                if (pos >= s.size() || s[pos] < '0' || s[pos] > '9') return fail("invalid fraction");
                while (pos < s.size() && s[pos] >= '0' && s[pos] <= '9') ++pos;
            }
            if (pos < s.size() && (s[pos] == 'e' || s[pos] == 'E')) {
                ++pos;
                if (pos < s.size() && (s[pos] == '+' || s[pos] == '-')) ++pos;
                if (pos >= s.size() || s[pos] < '0' || s[pos] > '9') return fail("invalid exponent");
                while (pos < s.size() && s[pos] >= '0' && s[pos] <= '9') ++pos;
            }
            std::string token = s.substr(start, pos - start);
            char* end = nullptr;
            double v = std::strtod(token.c_str(), &end);
            if (!end || *end != '\0' || !std::isfinite(v)) return fail("number out of range");
            out = Value(v);
            return true;
        }
        return fail("unexpected character");
    }
};

}  // namespace

std::string Value::dump(int indent) const {
    std::string out;
    dump_impl(*this, out, indent, 0);
    return out;
}

std::optional<Value> Value::parse(const std::string& text, std::string* error) {
    Parser parser(text);
    Value value;
    if (!parser.parse_value(value, 0)) {
        if (error) *error = parser.error;
        return std::nullopt;
    }
    parser.skip_ws();
    if (parser.pos != text.size()) {
        if (error) *error = "trailing characters after JSON value at byte " + std::to_string(parser.pos);
        return std::nullopt;
    }
    return value;
}

}  // namespace csp::json
