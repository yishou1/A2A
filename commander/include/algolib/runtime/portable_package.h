#pragma once

#include <filesystem>
#include <string>
#include <nlohmann/json.hpp>
#include "algolib/core/algorithm_entry.h"

namespace algolib {
// Portable v1 uses standard, uncompressed ZIP, capped at 512 MiB / 4096 files.
// No executable code or external services are loaded by this package format.
constexpr std::size_t kPortablePackageLimit = 512ULL * 1024 * 1024;
nlohmann::json PortablePackageManifest(const AlgorithmEntry& entry);
std::string ExportPortablePackage(const AlgorithmEntry& entry);
void InstallPortablePackage(const std::string& zip_bytes,
                            const std::filesystem::path& new_directory);
AlgorithmEntry LoadPortableEntry(const std::filesystem::path& directory);
}  // namespace algolib
