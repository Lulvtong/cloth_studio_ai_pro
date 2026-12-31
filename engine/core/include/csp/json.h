#pragma once

#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <vector>

namespace csp::json {

// A small self-contained JSON value/parser/serializer used by the engine.
// It intentionally supports only the subset needed by the local IPC protocol
// (no comments, no NaN/Infinity, no trailing garbage, bounded nesting depth).
struct Value {
    enum class Type { Null, Bool, Number, String, Array, Object };

    Type type = Type::Null;
    bool boolean = false;
    double number = 0.0;
    std::string string;
    std::vector<Value> array;
    std::map<std::string, Value> object;

    Value() = default;
    Value(std::nullptr_t) : type(Type::Null) {}
    Value(bool b) : type(Type::Bool), boolean(b) {}
    Value(int v) : type(Type::Number), number(static_cast<double>(v)) {}
    Value(int64_t v) : type(Type::Number), number(static_cast<double>(v)) {}
    Value(uint32_t v) : type(Type::Number), number(static_cast<double>(v)) {}
    Value(uint64_t v) : type(Type::Number), number(static_cast<double>(v)) {}
    Value(double v) : type(Type::Number), number(v) {}
    Value(const char* s) : type(Type::String), string(s ? s : "") {}
    Value(std::string s) : type(Type::String), string(std::move(s)) {}

    static Value make_array() {
        Value v;
        v.type = Type::Array;
        return v;
    }
    static Value make_object() {
        Value v;
        v.type = Type::Object;
        return v;
    }

    bool is_null() const { return type == Type::Null; }
    bool is_bool() const { return type == Type::Bool; }
    bool is_number() const { return type == Type::Number; }
    bool is_string() const { return type == Type::String; }
    bool is_array() const { return type == Type::Array; }
    bool is_object() const { return type == Type::Object; }

    double as_number(double fallback = 0.0) const { return is_number() ? number : fallback; }
    int as_int(int fallback = 0) const {
        return is_number() ? static_cast<int>(number) : fallback;
    }
    int64_t as_i64(int64_t fallback = 0) const {
        return is_number() ? static_cast<int64_t>(number) : fallback;
    }
    uint32_t as_u32(uint32_t fallback = 0) const {
        return is_number() ? static_cast<uint32_t>(number) : fallback;
    }
    uint64_t as_u64(uint64_t fallback = 0) const {
        return is_number() ? static_cast<uint64_t>(number) : fallback;
    }
    bool as_bool(bool fallback = false) const { return is_bool() ? boolean : fallback; }
    const std::string& as_string() const { return string; }

    bool contains(const std::string& key) const {
        return is_object() && object.find(key) != object.end();
    }
    const Value* find(const std::string& key) const {
        if (!is_object()) return nullptr;
        auto it = object.find(key);
        return it == object.end() ? nullptr : &it->second;
    }
    Value& operator[](const std::string& key) {
        if (type != Type::Object) {
            type = Type::Object;
            object.clear();
        }
        return object[key];
    }
    const Value& at(const std::string& key) const {
        static const Value kNull;
        auto it = object.find(key);
        return it == object.end() ? kNull : it->second;
    }

    std::string dump(int indent = -1) const;
    static std::optional<Value> parse(const std::string& text, std::string* error = nullptr);
};

}  // namespace csp::json
