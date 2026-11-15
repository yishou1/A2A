A2A + AMOS / Native Windows x64 CPU offline release

Supported: Windows 10/11 x64. Windows 7 is NOT supported by this release.
No WSL, Docker, system Python, Node.js, Conda or online package installation.

1. Copy/extract the complete directory to a writable local SSD path, for
   example D:\A2A. Do not run it from a ZIP file or USB drive.
2. Run Install.cmd. It verifies every release file, checks bundled libraries
   and installs the supplied VC++ runtime if necessary (may require elevation).
3. Run Start.cmd. Initial CPU model loading may take several minutes.
4. Open http://127.0.0.1:5000/ for the demo, and
   http://127.0.0.1:5000/algolib/ for the algorithm console.
5. A C++ application can POST JSON to http://127.0.0.1:8088/run directly.
   See sdk/call_algorithm.cpp (Windows SDK only).
6. Run SelfTest.cmd to check services and real CPU ONNX inference.
7. Run Stop.cmd when finished. Keep the initialized installation at its fixed
   path; this first release does not automatically migrate registry paths.

Minimum: 16 GB physical RAM class (15 GiB visible), 5 GiB free AFTER unpacking.
Starting the complete system also requires 8 GiB currently available RAM.
32 GB RAM is preferred for the complete CPU demo. The archive, extracted
package and runtime data need additional space. Use the measured package size.

Data and logs:
  data/logs/                 per-service logs
  data/preflight.json        machine checks
  data/algorithm-status.json actual registered/disabled/unavailable algorithms
  data/self-test.json        health and real ONNX inference result
  app/algorithmrepo/knowledge_bases/.../records/  retrieval records
  app/amos-platform/instance/ and app/commander/.a2a_state/ may hold service data
Back up the complete installed directory while stopped; keep data on upgrade.
This first release does not provide an automatic in-place upgrade mechanism.

Behavior and limitations:
  - Qwen planning and embedding calls use bundled local models, with no cloud key.
  - TIA perception mock mode is explicitly ENABLED in config/deployment.json.
    Missing specialized perception weights are not presented as real inference.
  - The self-test classifier uses a synthetic reference model. Passing it does
    not establish domain accuracy or verify every algorithm.
  - Start refuses occupied ports owned by unrelated processes; Stop only stops
    processes matching saved PID, start time and executable identity.
  - A sealed package is a build candidate, not evidence of Windows acceptance.
    The publisher must test it on a clean disconnected Windows computer.
  - Install validates the original release files. Editing immutable package
    files invalidates those checks; keep per-machine/runtime data separate.
