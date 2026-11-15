// Windows SDK sample, no Python/third-party C++ dependencies on the caller.
// MSVC: cl /EHsc /std:c++17 call_algorithm.cpp winhttp.lib
// This sample calls the synthetic-reference CPU classifier, not a workflow.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <winhttp.h>
#include <iostream>
#include <stdexcept>
#include <string>

class HttpHandle {
public:
    explicit HttpHandle(HINTERNET handle) : handle_(handle) {
        if (!handle_) throw std::runtime_error("WinHTTP error " + std::to_string(GetLastError()));
    }
    ~HttpHandle() { WinHttpCloseHandle(handle_); }
    HttpHandle(const HttpHandle&) = delete;
    HttpHandle& operator=(const HttpHandle&) = delete;
    operator HINTERNET() const { return handle_; }
private:
    HINTERNET handle_;
};

int main() {
    try {
        HttpHandle session(WinHttpOpen(L"A2A-Cpp-Example/1", WINHTTP_ACCESS_TYPE_NO_PROXY,
                                      WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0));
        if (!WinHttpSetTimeouts(session, 5000, 5000, 30000, 30000))
            throw std::runtime_error("Cannot set WinHTTP timeouts");
        HttpHandle connection(WinHttpConnect(session, L"127.0.0.1", 8088, 0));
        HttpHandle request(WinHttpOpenRequest(connection, L"POST", L"/run", nullptr,
                                              WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES, 0));
        std::string body = R"({"algorithm_id":"intent_gaussian_naive_bayes_onnx","version":"1.0.0","backend_type":"onnx","inputs":{"features":[[0.2,0.3,0.8,0.1,0.4]]}})";
        if (!WinHttpSendRequest(request, L"Content-Type: application/json\r\n", DWORD(-1L),
                                body.data(), static_cast<DWORD>(body.size()),
                                static_cast<DWORD>(body.size()), 0) ||
            !WinHttpReceiveResponse(request, nullptr))
            throw std::runtime_error("Algorithm request failed: " + std::to_string(GetLastError()));
        DWORD status = 0, size = sizeof(status);
        if (!WinHttpQueryHeaders(request, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
                                  WINHTTP_HEADER_NAME_BY_INDEX, &status, &size, WINHTTP_NO_HEADER_INDEX))
            throw std::runtime_error("Cannot read HTTP status");
        std::string response;
        char buffer[8192];
        DWORD received = 0;
        while (true) {
            if (!WinHttpReadData(request, buffer, sizeof(buffer), &received))
                throw std::runtime_error("Cannot read algorithm response");
            if (!received) break;
            response.append(buffer, received);
            if (response.size() > 4 * 1024 * 1024)
                throw std::runtime_error("Response exceeded 4 MiB limit");
        }
        std::cout << "HTTP " << status << '\n' << response << '\n';
        return status == 200 ? 0 : 1;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
