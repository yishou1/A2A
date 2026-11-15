#pragma once
#include "algolib_local.h"
#include <stdexcept>
#include <string>
#include <utility>

namespace algolib_local {
inline void Check(int status, char* error) {
    const std::string message = error ? error : "Local model operation failed";
    alm_free_string(error);
    if (status != 0) throw std::runtime_error(message);
}
inline void DownloadModelPackage(const std::string& server, const std::string& id,
                                const std::string& version, const std::string& directory) {
    char* error = nullptr;
    const int rc = alm_download_model(server.c_str(), id.c_str(), version.c_str(), directory.c_str(), &error);
    Check(rc, error);
}
inline void InstallModelPackage(const std::string& zip, const std::string& directory) {
    char* error = nullptr;
    const int rc = alm_install_model(zip.c_str(), directory.c_str(), &error);
    Check(rc, error);
}
class LocalModel {
public:
    explicit LocalModel(const std::string& directory) {
        char* error = nullptr;
        const int rc = alm_open_model(directory.c_str(), &model_, &error);
        Check(rc, error);
    }
    ~LocalModel() { alm_close_model(model_); }
    LocalModel(const LocalModel&) = delete;
    LocalModel& operator=(const LocalModel&) = delete;
    LocalModel(LocalModel&& other) noexcept : model_(std::exchange(other.model_, nullptr)) {}
    LocalModel& operator=(LocalModel&& other) noexcept {
        if (this != &other) { alm_close_model(model_); model_ = std::exchange(other.model_, nullptr); }
        return *this;
    }
    std::string Predict(const std::string& inputs_json) {
        char* error = nullptr; char* output = nullptr;
        const int rc = alm_predict_json(model_, inputs_json.c_str(), &output, &error);
        Check(rc, error);
        std::string result;
        try { result = output ? output : ""; }
        catch (...) { alm_free_string(output); throw; }
        alm_free_string(output);
        return result;
    }
private:
    alm_model* model_ = nullptr;
};
} // namespace algolib_local
