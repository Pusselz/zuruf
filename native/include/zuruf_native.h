// Zuruf native layer: C ABI used by the Swift app.
// Screen capture with Windows.Graphics.Capture (WGC) -> D3D11 -> CPU copy,
// scaling, JPEG (WIC) and a small gray thumbnail for the freshness check.
#pragma once
#include <stdint.h>

#ifdef ZURUF_NATIVE_EXPORTS
#define FF_API __declspec(dllexport)
#else
#define FF_API __declspec(dllimport)
#endif

#ifdef __cplusplus
extern "C" {
#endif

// Result codes: 0 = ok, < 0 = error (see ff_last_error()).
typedef struct ff_frame_info {
    uint64_t frame_id;       // increases with every new frame from WGC
    int64_t  frame_qpc;      // QueryPerformanceCounter value when the frame arrived
    int32_t  src_width;      // capture size in physical pixels
    int32_t  src_height;
    int32_t  out_width;      // size of the encoded image
    int32_t  out_height;
    double   copy_ms;        // GPU->CPU copy
    double   scale_ms;       // CPU downscale
    double   encode_ms;      // JPEG encode
} ff_frame_info;

// Starts capture of one monitor. index 0 = primary monitor, then others in
// EnumDisplayMonitors order. Returns 0 on success.
FF_API int32_t ff_capture_start(int32_t monitor_index);
FF_API void    ff_capture_stop(void);

// Monitor rectangle in virtual-desktop physical pixels.
FF_API int32_t ff_capture_monitor_rect(int32_t* x, int32_t* y, int32_t* w, int32_t* h);

// Waits up to timeout_ms for at least one frame. Returns 0 when a frame is there.
FF_API int32_t ff_capture_wait_first(int32_t timeout_ms);

// Latest frame id (0 = no frame yet).
FF_API uint64_t ff_capture_frame_id(void);

// Encodes the latest frame as JPEG, scaled so that width <= max_width.
// *out is allocated by the DLL; free it with ff_free().
FF_API int32_t ff_capture_jpeg(int32_t max_width, int32_t quality,
                               uint8_t** out, int32_t* out_len, ff_frame_info* info);

// Writes a gray (8 bit) thumbnail of the latest frame into buf.
// Thumbnail width = thumb_width, height keeps the aspect ratio.
// buf must hold thumb_width * thumb_height bytes; *out_h returns the height.
FF_API int32_t ff_capture_thumb(int32_t thumb_width, uint8_t* buf, int32_t buf_len,
                                int32_t* out_h, uint64_t* frame_id);

// Same as ff_capture_thumb, but from the CPU copy of the last ff_capture_jpeg (no new
// frame is taken): the thumbnail belongs to exactly the picture the model gets.
FF_API int32_t ff_capture_thumb_current(int32_t thumb_width, uint8_t* buf, int32_t buf_len,
                                        int32_t* out_h, uint64_t* frame_id);

// Encodes a region (source pixels of the monitor) of the latest frame as JPEG,
// scaled so that width <= max_width. Used for "inspect" (zoomed view).
FF_API int32_t ff_capture_jpeg_region(int32_t x, int32_t y, int32_t w, int32_t h,
                                      int32_t max_width, int32_t quality,
                                      uint8_t** out, int32_t* out_len, ff_frame_info* info);

FF_API void ff_free(void* p);
FF_API const char* ff_last_error(void);

// Requests 1 ms Windows timer resolution for accurate short sleeps (pair with ff_timer_end).
FF_API void ff_timer_begin(void);
FF_API void ff_timer_end(void);

// Helper: writes a JPEG of the latest frame to a file (for debugging).
FF_API int32_t ff_capture_save_jpeg(const char* path_utf8, int32_t max_width, int32_t quality);

// Monitors in the same order as ff_capture_start (0 = primary). Only lists them.
FF_API int32_t ff_monitor_count(void);
FF_API int32_t ff_monitor_rect_at(int32_t index, int32_t* x, int32_t* y, int32_t* w, int32_t* h);

// Scales a BGRA picture (width <= max_width) and encodes it as JPEG. No screen access;
// used for monitor previews and offline tests with generated pictures. Free *out with ff_free().
FF_API int32_t ff_encode_bgra_jpeg(const uint8_t* bgra, int32_t w, int32_t h, int32_t max_width, int32_t quality,
                                   uint8_t** out, int32_t* out_len, int32_t* out_w, int32_t* out_h);

// Small JPEG preview of another monitor (GDI copy, scaled while copying). Free *out with ff_free().
FF_API int32_t ff_preview_monitor_jpeg(int32_t index, int32_t max_width, int32_t quality,
                                       uint8_t** out, int32_t* out_len, int32_t* out_w, int32_t* out_h);

// Decodes a JPEG into BGRA (tests). Free *out with ff_free().
FF_API int32_t ff_decode_jpeg_bgra(const uint8_t* jpg, int32_t len, uint8_t** out, int32_t* w, int32_t* h);

// Video path measurement (local only): latest frame -> GPU scale + NV12 ->
// hardware H.264 encoder (Media Foundation). Runs fps*seconds frames.
// out_h264_path may be NULL; otherwise the Annex-B stream is written there.
typedef struct ff_video_stats {
    int32_t width, height;        // encoded size (multiple of 16)
    int32_t frames_in, frames_out, frames_dropped, keyframes;
    int64_t bytes;
    double  convert_ms_median;    // GPU scale + BGRA->NV12, until the GPU is done
    double  encode_ms_median;     // frame handed to encoder -> H.264 data back
    double  encode_ms_max;
    double  first_output_ms;
    double  wall_ms;
    char    encoder_name[128];
} ff_video_stats;
FF_API int32_t ff_video_benchmark(int32_t width, int32_t fps, int32_t seconds, int32_t kbps,
                                  const char* out_h264_path, ff_video_stats* stats);

#ifdef __cplusplus
}
#endif
