#include "algolib/runtime/portable_package.h"

#include <algorithm>
#include <array>
#include <cctype>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <map>
#include <set>
#include <stdexcept>
#include <vector>
#include "algolib/core/algorithm_card.h"
#include "algolib/io/sha256.h"
#include "algolib/io/yaml_utils.h"

namespace algolib {
namespace {
using json = nlohmann::json;
namespace fs = std::filesystem;
constexpr const char* kManifest = "portable-manifest.json";
constexpr const char* kFormat = "algolib.onnx-package.v1";
using Files = std::map<std::string, std::string>;

void Require(bool condition, const std::string& message) {
    if (!condition) throw std::runtime_error(message);
}
std::string Lower(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return std::tolower(c); });
    return s;
}
void SafeName(const std::string& name) {
    Require(!name.empty() && name.size() < 1024 && name.front() != '/', "Invalid package path");
    Require(name.find_first_of("\\:\"<>|?*") == std::string::npos &&
            std::none_of(name.begin(), name.end(), [](unsigned char c) { return c < 32; }),
            "Unsupported package path: " + name);
    std::size_t start = 0;
    while (start < name.size()) {
        auto end = name.find('/', start);
        auto part = name.substr(start, end == std::string::npos ? end : end - start);
        Require(!part.empty() && part != "." && part != ".." && part.back() != '.' && part.back() != ' ',
                "Unsafe package path: " + name);
        auto base = Lower(part.substr(0, part.find('.')));
        Require(base != "con" && base != "prn" && base != "aux" && base != "nul" &&
                !(base.size() == 4 && (base.substr(0, 3) == "com" || base.substr(0, 3) == "lpt") &&
                  base[3] >= '0' && base[3] <= '9'), "Reserved package path: " + name);
        if (end == std::string::npos) break;
        start = end + 1;
        Require(start < name.size(), "Directory entries are not allowed");
    }
}
std::string Read(const fs::path& path) {
    Require(fs::is_regular_file(path) && !fs::is_symlink(path), "Missing regular file: " + path.u8string());
    auto size = fs::file_size(path);
    Require(size <= kPortablePackageLimit, "Package file exceeds 512 MiB limit");
    std::ifstream in(path, std::ios::binary);
    Require(bool(in), "Cannot open: " + path.u8string());
    std::string data(static_cast<std::size_t>(size), '\0');
    in.read(data.data(), static_cast<std::streamsize>(size));
    Require(static_cast<std::uint64_t>(in.gcount()) == size, "Incomplete file read");
    return data;
}
void NoSymlinks(const fs::path& root, const std::string& name) {
    SafeName(name);
    fs::path current = root;
    for (const auto& part : fs::u8path(name)) {
        current /= part;
        Require(!fs::is_symlink(fs::symlink_status(current)), "Symlink in package: " + name);
    }
}
void CheckReferences(const AlgorithmCard& card, const Files& files) {
    const auto& m = card.machine_spec;
    Require(card.backend_type == BackendType::kOnnx && m.runtime.backend_type == BackendType::kOnnx,
            "Only ONNX packages support independent local inference");
    Require(m.runtime.execution_provider.empty() || m.runtime.execution_provider == "cpu",
            "Portable v1 supports CPU execution only");
    Require(m.preprocess.has_value() && m.postprocess.has_value(), "Missing processing contract");
    std::vector<std::string> refs{m.runtime.model_uri, m.input_schema_ref, m.output_schema_ref,
                                 m.preprocess->config_uri, m.postprocess->config_uri};
    if (!m.tensor_contract_ref.empty()) refs.push_back(m.tensor_contract_ref);
    if (!m.postprocess->label_map_uri.empty()) refs.push_back(m.postprocess->label_map_uri);
    if (m.tokenizer && !m.tokenizer->tokenizer_uri.empty()) refs.push_back(m.tokenizer->tokenizer_uri);
    for (const auto& ref : refs) {
        SafeName(ref);
        Require(files.count(ref) != 0, "Package reference is not self-contained: " + ref);
    }
}
Files Collect(const AlgorithmEntry& entry) {
    Require(entry.key.backend_type == BackendType::kOnnx, "Only ONNX packages can be exported");
    Require(entry.status != AlgorithmStatus::kDeleted && entry.status != AlgorithmStatus::kDraft,
            "Package must be validated before export");
    Files files;
    std::set<std::string> names;
    std::size_t total = 0;
    for (const auto& item : fs::recursive_directory_iterator(entry.package_root)) {
        Require(!item.is_symlink(), "Package must not contain symlinks");
        if (item.is_directory()) continue;
        Require(item.is_regular_file(), "Unsupported package file");
        auto name = fs::relative(item.path(), entry.package_root).generic_u8string();
        if (name == kManifest) continue;
        SafeName(name);
        Require(names.insert(Lower(name)).second, "Case-colliding package paths");
        auto size = item.file_size();
        Require(size <= kPortablePackageLimit - total, "Package exceeds 512 MiB limit");
        total += static_cast<std::size_t>(size);
        Require(files.size() < 4095, "Too many package files");
        files.emplace(name, Read(item.path()));
    }
    Require(files.count("algorithm_card.yaml") != 0, "Missing algorithm_card.yaml");
    CheckReferences(entry.card, files);
    return files;
}
json MakeManifest(const AlgorithmEntry& entry, const Files& files) {
    json rows = json::array();
    for (const auto& [name, data] : files)
        rows.push_back({{"path", name}, {"size", data.size()}, {"sha256", ComputeSha256Hex(data)}});
    return {{"format", kFormat}, {"algorithm_id", entry.key.algorithm_id}, {"version", entry.key.version},
            {"backend_type", "onnx"}, {"execution_provider", "cpu"},
            {"runtime", {{"sdk_abi", 1}, {"onnxruntime_build", "1.20.1"}}},
            {"card", "algorithm_card.yaml"}, {"files", rows}};
}
std::uint32_t Crc(const std::string& data) {
    static const auto table = [] {
        std::array<std::uint32_t, 256> t{};
        for (std::uint32_t n = 0; n < 256; ++n) {
            auto c = n;
            for (int k = 0; k < 8; ++k) c = (c >> 1) ^ ((c & 1) ? 0xedb88320U : 0U);
            t[n] = c;
        }
        return t;
    }();
    std::uint32_t c = 0xffffffffU;
    for (unsigned char v : data) c = table[(c ^ v) & 255] ^ (c >> 8);
    return c ^ 0xffffffffU;
}
void U16(std::string& b, std::uint16_t n) {
    b.push_back(static_cast<char>(n)); b.push_back(static_cast<char>(n >> 8));
}
void U32(std::string& b, std::uint32_t n) { U16(b, n & 65535); U16(b, n >> 16); }
std::uint32_t At(const std::string& b, std::size_t p, int bytes) {
    Require(p <= b.size() && std::size_t(bytes) <= b.size() - p, "Truncated ZIP");
    std::uint32_t n = 0;
    for (int i = 0; i < bytes; ++i) n |= std::uint32_t(static_cast<unsigned char>(b[p + i])) << (8 * i);
    return n;
}
std::string Zip(const Files& files) {
    std::string out, directory;
    for (const auto& [name, data] : files) {
        const auto offset = out.size(); const auto crc = Crc(data);
        U32(out, 0x04034b50); U16(out, 20); U16(out, 0x800); U16(out, 0);
        U16(out, 0); U16(out, 33); U32(out, crc); U32(out, data.size()); U32(out, data.size());
        U16(out, name.size()); U16(out, 0); out += name; out += data;
        U32(directory, 0x02014b50); U16(directory, 20); U16(directory, 20); U16(directory, 0x800);
        U16(directory, 0); U16(directory, 0); U16(directory, 33); U32(directory, crc);
        U32(directory, data.size()); U32(directory, data.size()); U16(directory, name.size());
        U16(directory, 0); U16(directory, 0); U16(directory, 0); U16(directory, 0);
        U32(directory, 0); U32(directory, offset); directory += name;
    }
    const auto offset = out.size(); out += directory;
    U32(out, 0x06054b50); U16(out, 0); U16(out, 0); U16(out, files.size()); U16(out, files.size());
    U32(out, directory.size()); U32(out, offset); U16(out, 0);
    Require(out.size() <= kPortablePackageLimit, "ZIP exceeds 512 MiB limit");
    return out;
}
Files Unzip(const std::string& b) {
    Require(b.size() >= 22 && b.size() <= kPortablePackageLimit, "Invalid ZIP size");
    const auto e = b.size() - 22;
    Require(At(b,e,4) == 0x06054b50 && At(b,e+4,2) == 0 && At(b,e+6,2) == 0 &&
            At(b,e+20,2) == 0, "Expected portable v1 ZIP (no ZIP64, split archive or comment)");
    const auto count = At(b,e+10,2); const auto central = At(b,e+16,4);
    Require(count > 0 && count <= 4096 && At(b,e+8,2) == count &&
            central <= e && At(b,e+12,4) == e-central, "Invalid ZIP directory");
    Files files; std::set<std::string> names;
    std::size_t p = central, next_local = 0;
    for (std::uint32_t i = 0; i < count; ++i) {
        Require(At(b,p,4) == 0x02014b50 && At(b,p+8,2) == 0x800 && At(b,p+10,2) == 0 &&
                At(b,p+30,2) == 0 && At(b,p+32,2) == 0 && At(b,p+34,2) == 0,
                "Unsupported ZIP entry (only portable v1 stored files are accepted)");
        const auto size = At(b,p+24,4), len = At(b,p+28,2), local = At(b,p+42,4);
        Require(At(b,p+20,4) == size && local == next_local && p+46+len <= e, "Invalid ZIP entry");
        const auto name = b.substr(p+46,len); SafeName(name);
        Require(names.insert(Lower(name)).second, "Duplicate ZIP path");
        Require(At(b,local,4) == 0x04034b50 && At(b,local+6,2) == 0x800 &&
                At(b,local+8,2) == 0 && At(b,local+26,2) == len && At(b,local+28,2) == 0 &&
                At(b,local+18,4) == size && At(b,local+22,4) == size, "Invalid ZIP local header");
        const std::size_t data_start = std::size_t(local)+30+len;
        Require(data_start <= central && size <= central-data_start &&
                b.substr(local+30,len) == name, "Invalid ZIP data bounds");
        auto data = b.substr(data_start,size);
        Require(Crc(data) == At(b,p+16,4) && At(b,local+14,4) == At(b,p+16,4), "ZIP CRC mismatch");
        files.emplace(name,std::move(data)); next_local = data_start+size; p += 46+len;
    }
    Require(p == e && next_local == central, "Unexpected ZIP content");
    return files;
}
json Validate(const Files& files) {
    Require(files.count(kManifest) == 1, "Missing portable manifest");
    const auto manifest = json::parse(files.at(kManifest));
    Require(manifest.at("format") == kFormat && manifest.at("backend_type") == "onnx" &&
            manifest.at("execution_provider") == "cpu" && manifest.at("runtime").at("sdk_abi") == 1 &&
            manifest.at("card") == "algorithm_card.yaml", "Unsupported portable package contract");
    const auto& rows = manifest.at("files");
    Require(rows.is_array() && rows.size()+1 == files.size(), "Manifest file count mismatch");
    std::set<std::string> seen;
    for (const auto& row : rows) {
        auto name = row.at("path").get<std::string>(); SafeName(name);
        Require(name != kManifest && seen.insert(Lower(name)).second && files.count(name), "Invalid manifest file");
        const auto& data = files.at(name);
        Require(row.at("size") == data.size() && row.at("sha256") == ComputeSha256Hex(data),
                "SHA-256 / size mismatch: " + name);
    }
    return manifest;
}
} // namespace

nlohmann::json PortablePackageManifest(const AlgorithmEntry& entry) {
    const auto files = Collect(entry);
    return MakeManifest(entry, files);
}
std::string ExportPortablePackage(const AlgorithmEntry& entry) {
    auto files = Collect(entry);
    files.emplace(kManifest, MakeManifest(entry, files).dump(2));
    return Zip(files);
}
void InstallPortablePackage(const std::string& bytes, const fs::path& directory) {
    const auto files = Unzip(bytes);
    Validate(files);
    Require(!fs::exists(directory) && !fs::is_symlink(fs::symlink_status(directory)),
            "Destination already exists; use a new version directory");
    if (!directory.parent_path().empty()) fs::create_directories(directory.parent_path());
    auto stage = directory;
    stage += ".partial-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count());
    Require(fs::create_directory(stage), "Cannot create staging directory");
    try {
        for (const auto& [name, data] : files) {
            auto target = stage / fs::u8path(name);
            fs::create_directories(target.parent_path());
            std::ofstream out(target, std::ios::binary);
            out.write(data.data(), static_cast<std::streamsize>(data.size()));
            out.close(); Require(bool(out), "Failed writing package file: " + name);
        }
        LoadPortableEntry(stage);
        fs::rename(stage, directory);
    } catch (...) { fs::remove_all(stage); throw; }
}
AlgorithmEntry LoadPortableEntry(const fs::path& directory) {
    Require(fs::is_directory(directory) && !fs::is_symlink(directory), "Invalid model directory");
    const auto manifest = json::parse(Read(directory/kManifest));
    Files files;
    files.emplace(kManifest, Read(directory/kManifest));
    Require(manifest.at("files").is_array() && manifest.at("files").size() < 4096, "Invalid file manifest");
    std::size_t total = files.at(kManifest).size();
    for (const auto& row : manifest.at("files")) {
        const auto name = row.at("path").get<std::string>();
        NoSymlinks(directory, name);
        const auto size = fs::file_size(directory/fs::u8path(name));
        Require(size <= kPortablePackageLimit-total, "Package exceeds 512 MiB limit");
        total += static_cast<std::size_t>(size);
        Require(files.emplace(name,Read(directory/fs::u8path(name))).second, "Duplicate manifest entry");
    }
    Validate(files);
    auto yaml = YamlUtils::LoadYamlFile(directory/"algorithm_card.yaml");
    Require(yaml.ok(), yaml.status().message());
    auto parsed = AlgorithmCardFromJson(YamlUtils::YamlNodeToJson(yaml.value()));
    Require(parsed.ok(), parsed.status().message());
    const auto& card = parsed.value();
    CheckReferences(card,files);
    Require(manifest.at("algorithm_id") == card.algorithm_id && manifest.at("version") == card.version,
            "Model identity does not match manifest");
    AlgorithmEntry entry;
    entry.key = {card.algorithm_id,card.version,card.backend_type};
    entry.card = card; entry.package_root = fs::absolute(directory); entry.card_path = entry.package_root/"algorithm_card.yaml";
    entry.status = AlgorithmStatus::kValidated;
    return entry;
}
} // namespace algolib
