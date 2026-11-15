#include "algolib_local.hpp"
#include <fstream>
#include <iostream>
#include <iterator>

// This program is also a usable CLI: download once, then run without a server.
int main(int argc,char** argv) {
    try {
        if (argc == 6 && std::string(argv[1]) == "download") {
            algolib_local::DownloadModelPackage(argv[2],argv[3],argv[4],argv[5]);
            std::cout << "Model downloaded and installed. Future inference uses local files only.\n";
        } else if (argc == 4 && std::string(argv[1]) == "install") {
            algolib_local::InstallModelPackage(argv[2],argv[3]);
            std::cout << "Model installed from local ZIP.\n";
        } else if (argc == 4 && std::string(argv[1]) == "run") {
            std::ifstream file(argv[3],std::ios::binary);
            if (!file) throw std::runtime_error("Cannot read inputs JSON file");
            const std::string inputs((std::istreambuf_iterator<char>(file)),{});
            algolib_local::LocalModel model(argv[2]);
            std::cout << model.Predict(inputs) << '\n';
        } else {
            std::cerr << "Usage:\n  local_model download http://host:8088 algorithm_id version new_directory\n"
                         "  local_model install package.zip new_directory\n"
                         "  local_model run model_directory inputs.json\n";
            return 2;
        }
        return 0;
    } catch (const std::exception& ex) { std::cerr << ex.what() << '\n'; return 1; }
}
