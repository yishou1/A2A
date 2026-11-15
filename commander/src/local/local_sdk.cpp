#include "algolib/local/algolib_local.h"
#include "algolib/runtime/portable_package.h"
#include "algolib/runtime/onnx_runner.h"
#include "algolib/core/schema_validator.h"
#include "algolib/io/file_utils.h"
#include <httplib.h>
#include <algorithm>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <memory>
#include <mutex>
#include <stdexcept>

#if !ALGOLIB_WITH_ONNXRUNTIME
#error The local SDK must be built with real ONNX Runtime (stubs are prohibited).
#endif

struct alm_model {
    algolib::AlgorithmEntry entry;
    algolib::OnnxRunner runner;
    algolib::SchemaValidator schema;
    std::mutex mutex;
};
namespace {
namespace fs = std::filesystem;
using json = nlohmann::json;
char* Copy(const std::string& value) {
    auto result = std::make_unique<char[]>(value.size()+1);
    std::memcpy(result.get(), value.c_str(), value.size()+1);
    return result.release();
}
template<class F> int Guard(char** error, F&& f) noexcept {
    if (error) *error = nullptr;
    try { f(); return 0; }
    catch (const std::exception& ex) { if (error) { try { *error = Copy(ex.what()); } catch (...) {} } }
    catch (...) { if (error) { try { *error = Copy("Unknown local SDK error"); } catch (...) {} } }
    return 1;
}
std::string Text(const char* s) {
    if (!s || !*s) throw std::runtime_error("Missing required string parameter");
    return s;
}
void Ok(const algolib::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}
std::string ReadZip(const fs::path& path) {
    const auto size = fs::file_size(path);
    if (size > algolib::kPortablePackageLimit) throw std::runtime_error("ZIP exceeds 512 MiB limit");
    const auto result = algolib::FileUtils::ReadTextFile(path);
    if (!result.ok()) throw std::runtime_error(result.status().ToString());
    return result.value();
}
std::string Segment(const char* value) {
    std::string encoded;
    constexpr const char* hex = "0123456789ABCDEF";
    for (unsigned char c : Text(value)) {
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
            c == '-' || c == '_' || c == '.') encoded += c;
        else { encoded += '%'; encoded += hex[c >> 4]; encoded += hex[c & 15]; }
    }
    return encoded;
}
} // namespace

const char* ALM_CALL alm_sdk_version(void) { return "1.0.0;abi=1;onnxruntime=1.20.1;cpu"; }
int ALM_CALL alm_download_model(const char* url, const char* id, const char* version,
                              const char* directory, char** error) {
    return Guard(error,[&] {
        auto base = Text(url);
        while (!base.empty() && base.back() == '/') base.pop_back();
        if (base.rfind("http://",0) != 0 || base.find('/',7) != std::string::npos ||
            base.find_first_of("?#@") != std::string::npos)
            throw std::runtime_error("Expected HTTP server origin, e.g. http://127.0.0.1:8088");
        const auto target = fs::absolute(fs::u8path(Text(directory)));
        if (fs::exists(target)) throw std::runtime_error("Destination already exists; choose a new version directory");
        httplib::Client client(base);
        client.set_connection_timeout(10,0); client.set_read_timeout(120,0);
        client.set_follow_location(false);
        std::string bytes;
        const auto route = "/algorithms/"+Segment(id)+"/"+Segment(version)+"/onnx/download";
        auto result = client.Get(route.c_str(),[&](const char* data,std::size_t size) {
            if (size > algolib::kPortablePackageLimit-bytes.size()) return false;
            bytes.append(data,size); return true;
        });
        if (!result) throw std::runtime_error("Model download failed or exceeded size limit: " + httplib::to_string(result.error()));
        if (result->status != 200) throw std::runtime_error("Model download HTTP "+std::to_string(result->status)+": "+bytes.substr(0,2048));
        // The installer checks every file before publishing the new directory.
        algolib::InstallPortablePackage(bytes,target);
        try {
            const auto entry = algolib::LoadPortableEntry(target);
            if (entry.key.algorithm_id != Text(id) || entry.key.version != Text(version))
                throw std::runtime_error("Downloaded model identity does not match request");
        } catch (...) { fs::remove_all(target); throw; }
    });
}
int ALM_CALL alm_install_model(const char* zip, const char* directory, char** error) {
    return Guard(error,[&] { algolib::InstallPortablePackage(ReadZip(fs::u8path(Text(zip))),
                                                           fs::absolute(fs::u8path(Text(directory)))); });
}
int ALM_CALL alm_open_model(const char* directory, alm_model** output, char** error) {
    if (output) *output = nullptr;
    return Guard(error,[&] {
        if (!output) throw std::runtime_error("Missing model output pointer");
        auto model = std::make_unique<alm_model>();
        model->entry = algolib::LoadPortableEntry(fs::u8path(Text(directory)));
        Ok(model->runner.Load(model->entry));
        *output = model.release();
    });
}
int ALM_CALL alm_predict_json(alm_model* model, const char* input, char** output, char** error) {
    if (output) *output = nullptr;
    return Guard(error,[&] {
        if (!model || !output) throw std::runtime_error("Missing model handle or result pointer");
        const auto raw = Text(input);
        const auto& constraints = model->entry.card.constraints;
        const auto max_bytes = constraints && constraints->max_request_bytes ?
            static_cast<std::size_t>(*constraints->max_request_bytes) : 16ULL*1024*1024;
        if (raw.size() > max_bytes) throw std::runtime_error("Input exceeds model request size limit");
        std::lock_guard<std::mutex> lock(model->mutex);
        algolib::AlgorithmRequest request;
        request.algorithm_id = model->entry.key.algorithm_id; request.version = model->entry.key.version;
        request.backend_type = algolib::BackendType::kOnnx;
        request.inputs = json::parse(raw);
        Ok(model->schema.ValidateInputForEntry(model->entry,request.inputs));
        auto result = model->runner.Run(request);
        if (!result.ok) throw std::runtime_error(result.error ? result.error->code+": "+result.error->message : "Local inference failed");
        Ok(model->schema.ValidateOutputForEntry(model->entry,result.outputs));
        result.usage["execution_location"] = "local_process";
        result.usage["network_required"] = false;
        *output = Copy(algolib::ToJson(result).dump());
    });
}
void ALM_CALL alm_close_model(alm_model* model) { delete model; }
void ALM_CALL alm_free_string(char* value) { delete[] value; }
