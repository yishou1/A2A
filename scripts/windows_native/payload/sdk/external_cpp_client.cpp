// Independent Windows HTTP client. No AlgoLib/Python DLLs or C++ libraries required.
// Build in an x64 MSVC developer prompt:
// cl /nologo /EHsc /std:c++17 /O2 /MT external_cpp_client.cpp winhttp.lib
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <winhttp.h>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <stdexcept>
#include <string>

class HttpHandle {
public:
    explicit HttpHandle(HINTERNET value) : value_(value) {
        if (!value_) fail("Create WinHTTP handle");
    }
    ~HttpHandle() { WinHttpCloseHandle(value_); }
    HttpHandle(const HttpHandle&) = delete;
    HttpHandle& operator=(const HttpHandle&) = delete;
    operator HINTERNET() const { return value_; }
    static void fail(const char* action) {
        throw std::runtime_error(std::string(action) + ": Windows error " +
                                 std::to_string(GetLastError()));
    }
private:
    HINTERNET value_;
};

struct HttpResponse {
    DWORD status;
    std::string body;
};

HttpResponse run_algorithm(const std::wstring& host, INTERNET_PORT port,
                           const std::string& json_request) {
    HttpHandle session(WinHttpOpen(L"A2A-External-Cpp-Client/1.0",
        WINHTTP_ACCESS_TYPE_NO_PROXY, WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0));
    if (!WinHttpSetTimeouts(session, 5000, 5000, 60000, 60000))
        HttpHandle::fail("Set timeouts");
    HttpHandle connection(WinHttpConnect(session, host.c_str(), port, 0));
    HttpHandle request(WinHttpOpenRequest(connection, L"POST", L"/run", nullptr,
        WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES, 0));
    if (!WinHttpSendRequest(request, L"Content-Type: application/json; charset=utf-8\r\n",
        static_cast<DWORD>(-1L), const_cast<char*>(json_request.data()),
        static_cast<DWORD>(json_request.size()), static_cast<DWORD>(json_request.size()), 0))
        HttpHandle::fail("Send request");
    if (!WinHttpReceiveResponse(request, nullptr))
        HttpHandle::fail("Receive response");
    HttpResponse result{};
    DWORD status_size = sizeof(result.status);
    if (!WinHttpQueryHeaders(request, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
        WINHTTP_HEADER_NAME_BY_INDEX, &result.status, &status_size, WINHTTP_NO_HEADER_INDEX))
        HttpHandle::fail("Read HTTP status");
    char buffer[8192];
    for (;;) {
        DWORD received = 0;
        if (!WinHttpReadData(request, buffer, sizeof(buffer), &received))
            HttpHandle::fail("Read response body");
        if (!received) break;
        result.body.append(buffer, received);
        if (result.body.size() > 8 * 1024 * 1024)
            throw std::runtime_error("Response exceeds 8 MiB");
    }
    return result;
}

int wmain(int argc, wchar_t* argv[]) {
    SetConsoleOutputCP(CP_UTF8);
    if (argc > 5 || (argc == 2 && std::wstring(argv[1]) == L"--help")) {
        std::cout << "Usage: external_cpp_client.exe [host] [port] [request.json] [response.json]\n"
                     "Defaults: 127.0.0.1 8088; built-in ONNX example request.\n"
                     "JSON files use UTF-8. response.json contains only the response body.\n"
                     "Exit codes: 0=HTTP 2xx, 2=HTTP error, 1=transport/file/argument error.\n"
                     "Applications must also parse JSON and check ok=true and outputs.\n";
        return argc > 5 ? 1 : 0;
    }
    try {
        const std::wstring host = argc > 1 ? argv[1] : L"127.0.0.1";
        if (host.empty()) throw std::runtime_error("Host cannot be empty");
        unsigned long port = 8088;
        if (argc > 2) {
            std::size_t consumed = 0;
            port = std::stoul(argv[2], &consumed);
            if (consumed != std::wstring(argv[2]).size() || port == 0 || port > 65535)
                throw std::runtime_error("Port must be between 1 and 65535");
        }
        std::string body = R"({"algorithm_id":"intent_gaussian_naive_bayes_onnx","version":"1.0.0","backend_type":"onnx","inputs":{"features":[[0.2,0.3,0.8,0.1,0.4]]}})";
        if (argc > 3) {
            std::ifstream input(std::filesystem::path(argv[3]), std::ios::binary);
            if (!input) throw std::runtime_error("Cannot open request JSON file");
            input.seekg(0, std::ios::end);
            const auto size = input.tellg();
            if (size <= 0 || size > 16 * 1024 * 1024)
                throw std::runtime_error("Request file must contain 1 byte to 16 MiB");
            input.seekg(0);
            body.assign(std::istreambuf_iterator<char>(input), std::istreambuf_iterator<char>());
            if (input.bad()) throw std::runtime_error("Cannot read request JSON file");
            if (body.compare(0, 3, "\xEF\xBB\xBF") == 0) body.erase(0, 3);
        }
        const auto response = run_algorithm(host, static_cast<INTERNET_PORT>(port), body);
        std::cout << "HTTP " << response.status << '\n' << response.body << '\n';
        if (argc > 4) {
            std::ofstream output(std::filesystem::path(argv[4]), std::ios::binary);
            if (!output) throw std::runtime_error("Cannot open response JSON file");
            output << response.body << '\n';
            output.close();
            if (!output) throw std::runtime_error("Cannot save response JSON file");
        }
        return response.status >= 200 && response.status < 300 ? 0 : 2;
    } catch (const std::exception& error) {
        std::cerr << "ERROR: " << error.what() << '\n';
        return 1;
    }
}
