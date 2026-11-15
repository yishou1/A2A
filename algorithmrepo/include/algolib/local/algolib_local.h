#ifndef ALGOLIB_LOCAL_H
#define ALGOLIB_LOCAL_H
#if defined(_WIN32)
# if defined(ALGOLIB_LOCAL_BUILD)
#  define ALM_API __declspec(dllexport)
# else
#  define ALM_API __declspec(dllimport)
# endif
# define ALM_CALL __cdecl
#else
# define ALM_API __attribute__((visibility("default")))
# define ALM_CALL
#endif
#ifdef __cplusplus
extern "C" {
#endif
typedef struct alm_model alm_model;
/* All strings and paths are UTF-8. Functions return 0 on success, 1 on error.
 * Output strings belong to the SDK; release with alm_free_string (never free/delete).
 * error may be NULL. Initialize output pointers to NULL. Model calls are serialized.
 * Close only after all calls on that handle have finished. No network is used by
 * open/predict/install; only download connects to the supplied HTTP server.
 */
ALM_API const char* ALM_CALL alm_sdk_version(void);
ALM_API int ALM_CALL alm_download_model(const char* base_url, const char* algorithm_id,
    const char* version, const char* new_directory, char** error);
ALM_API int ALM_CALL alm_install_model(const char* zip_path, const char* new_directory, char** error);
ALM_API int ALM_CALL alm_open_model(const char* directory, alm_model** model, char** error);
/* input_json is the business inputs object (the /run request's inputs field).
 * output_json is the full JSON result envelope, including ok, outputs and usage.
 */
ALM_API int ALM_CALL alm_predict_json(alm_model* model, const char* input_json,
    char** output_json, char** error);
ALM_API void ALM_CALL alm_close_model(alm_model* model);
ALM_API void ALM_CALL alm_free_string(char* value);
#ifdef __cplusplus
}
#endif
#endif
