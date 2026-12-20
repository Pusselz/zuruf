// Zuruf native layer. Own implementation on public Windows APIs:
// Windows.Graphics.Capture, Direct3D 11, WIC. See zuruf_native.h.
#define ZURUF_NATIVE_EXPORTS
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d11_4.h>
#include <dxgi1_2.h>
#include <wincodec.h>
#include <shcore.h>
#include <mfapi.h>
#include <mfidl.h>
#include <mftransform.h>
#include <mferror.h>
#include <codecapi.h>
#include <strmif.h>
#include <timeapi.h>
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <winrt/base.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Foundation.Metadata.h>
#include <winrt/Windows.Graphics.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>
#include <atomic>
#include <mutex>
#include <string>
#include <vector>
#include <cstring>
#include <algorithm>

#include "include/zuruf_native.h"

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "dxgi.lib")
#pragma comment(lib, "windowscodecs.lib")
#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "user32.lib")
#pragma comment(lib, "gdi32.lib")
#pragma comment(lib, "windowsapp.lib")
#pragma comment(lib, "mfplat.lib")
#pragma comment(lib, "mfuuid.lib")
#pragma comment(lib, "strmiids.lib")
#pragma comment(lib, "winmm.lib")

namespace wgc = winrt::Windows::Graphics::Capture;
namespace wgd = winrt::Windows::Graphics::DirectX;
namespace d3d = winrt::Windows::Graphics::DirectX::Direct3D11;

// Interface to get the DXGI surface out of a WinRT Direct3D surface.
struct __declspec(uuid("A9B3D012-3DF2-4EE3-B8D1-8695F457D3C1")) IDirect3DDxgiInterfaceAccess_ : ::IUnknown {
    virtual HRESULT __stdcall GetInterface(GUID const& id, void** object) = 0;
};

namespace {

std::mutex g_errMutex;
std::string g_lastError;
void setError(const std::string& s) { std::lock_guard<std::mutex> l(g_errMutex); g_lastError = s; }

double qpcMs(int64_t a, int64_t b) {
    static LARGE_INTEGER f = [] { LARGE_INTEGER x; QueryPerformanceFrequency(&x); return x; }();
    return double(b - a) * 1000.0 / double(f.QuadPart);
}
int64_t qpcNow() { LARGE_INTEGER t; QueryPerformanceCounter(&t); return t.QuadPart; }

struct GpuScaler {
    winrt::com_ptr<ID3D11VideoDevice> vdev;
    winrt::com_ptr<ID3D11VideoContext> vctx;
    winrt::com_ptr<ID3D11VideoProcessorEnumerator> venum;
    winrt::com_ptr<ID3D11VideoProcessor> vp;
    winrt::com_ptr<ID3D11VideoProcessorInputView> inView;
    winrt::com_ptr<ID3D11Texture2D> outTex;
    winrt::com_ptr<ID3D11VideoProcessorOutputView> outView;
    winrt::com_ptr<ID3D11Texture2D> staging;
    ID3D11Texture2D* inTexPtr = nullptr;
    int inW = 0, inH = 0, outW = 0, outH = 0;
    bool unavailable = false;

    bool ensure(ID3D11Device* dev, ID3D11DeviceContext* ctx, ID3D11Texture2D* src, int sw, int sh, int dw, int dh) {
        if (unavailable) return false;
        if (vp && inTexPtr == src && inW == sw && inH == sh && outW == dw && outH == dh) return true;
        inView = nullptr; outView = nullptr; outTex = nullptr; staging = nullptr; vp = nullptr; venum = nullptr;
        if (!vdev) {
            dev->QueryInterface(IID_PPV_ARGS(vdev.put()));
            ctx->QueryInterface(IID_PPV_ARGS(vctx.put()));
            if (!vdev || !vctx) { unavailable = true; return false; }
        }
        D3D11_VIDEO_PROCESSOR_CONTENT_DESC cd{};
        cd.InputFrameFormat = D3D11_VIDEO_FRAME_FORMAT_PROGRESSIVE;
        cd.InputFrameRate = { 60, 1 }; cd.InputWidth = sw; cd.InputHeight = sh;
        cd.OutputFrameRate = { 60, 1 }; cd.OutputWidth = dw; cd.OutputHeight = dh;
        cd.Usage = D3D11_VIDEO_USAGE_OPTIMAL_SPEED;
        if (FAILED(vdev->CreateVideoProcessorEnumerator(&cd, venum.put())) ||
            FAILED(vdev->CreateVideoProcessor(venum.get(), 0, vp.put()))) {
            unavailable = true; return false;
        }
        D3D11_VIDEO_PROCESSOR_INPUT_VIEW_DESC ivd{};
        ivd.ViewDimension = D3D11_VPIV_DIMENSION_TEXTURE2D;
        if (FAILED(vdev->CreateVideoProcessorInputView(src, venum.get(), &ivd, inView.put()))) {
            unavailable = true; return false;
        }
        D3D11_TEXTURE2D_DESC od{};
        od.Width = dw; od.Height = dh; od.MipLevels = 1; od.ArraySize = 1;
        od.Format = DXGI_FORMAT_B8G8R8A8_UNORM; od.SampleDesc.Count = 1;
        od.Usage = D3D11_USAGE_DEFAULT; od.BindFlags = D3D11_BIND_RENDER_TARGET;
        if (FAILED(dev->CreateTexture2D(&od, nullptr, outTex.put()))) { unavailable = true; return false; }
        D3D11_VIDEO_PROCESSOR_OUTPUT_VIEW_DESC ovd{};
        ovd.ViewDimension = D3D11_VPOV_DIMENSION_TEXTURE2D;
        if (FAILED(vdev->CreateVideoProcessorOutputView(outTex.get(), venum.get(), &ovd, outView.put()))) {
            unavailable = true; return false;
        }
        od.Usage = D3D11_USAGE_STAGING; od.BindFlags = 0; od.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        if (FAILED(dev->CreateTexture2D(&od, nullptr, staging.put()))) { unavailable = true; return false; }

        RECT srcR{ 0, 0, sw, sh }, dstR{ 0, 0, dw, dh };
        D3D11_VIDEO_PROCESSOR_COLOR_SPACE cs{};
        cs.RGB_Range = 0;  // full-range RGB (0-255)
        cs.Nominal_Range = D3D11_VIDEO_PROCESSOR_NOMINAL_RANGE_0_255;
        vctx->VideoProcessorSetStreamColorSpace(vp.get(), 0, &cs);
        vctx->VideoProcessorSetOutputColorSpace(vp.get(), &cs);
        vctx->VideoProcessorSetStreamSourceRect(vp.get(), 0, TRUE, &srcR);
        vctx->VideoProcessorSetStreamDestRect(vp.get(), 0, TRUE, &dstR);
        vctx->VideoProcessorSetOutputTargetRect(vp.get(), TRUE, &dstR);
        vctx->VideoProcessorSetStreamFrameFormat(vp.get(), 0, D3D11_VIDEO_FRAME_FORMAT_PROGRESSIVE);
        inTexPtr = src; inW = sw; inH = sh; outW = dw; outH = dh;
        return true;
    }

    // Scales src -> outTex on GPU and copies outTex -> staging. Caller maps staging.
    bool scaleToStaging(ID3D11Device* dev, ID3D11DeviceContext* ctx, ID3D11Texture2D* src, int sw, int sh, int dw, int dh) {
        if (!ensure(dev, ctx, src, sw, sh, dw, dh)) return false;
        D3D11_VIDEO_PROCESSOR_STREAM st{};
        st.Enable = TRUE;
        st.pInputSurface = inView.get();
        if (FAILED(vctx->VideoProcessorBlt(vp.get(), outView.get(), 0, 1, &st))) {
            unavailable = true;
            return false;
        }
        ctx->CopyResource(staging.get(), outTex.get());
        return true;
    }
};

struct Capture {
    winrt::com_ptr<ID3D11Device> device;
    winrt::com_ptr<ID3D11DeviceContext> context;
    d3d::IDirect3DDevice winrtDevice{ nullptr };
    wgc::GraphicsCaptureItem item{ nullptr };
    wgc::Direct3D11CaptureFramePool pool{ nullptr };
    wgc::GraphicsCaptureSession session{ nullptr };
    winrt::event_token token{};
    winrt::Windows::Graphics::SizeInt32 lastSize{};

    std::mutex mtx;                         // guards context + latest texture
    winrt::com_ptr<ID3D11Texture2D> latest; // copy of the newest frame (GPU)
    winrt::com_ptr<ID3D11Texture2D> staging;
    std::atomic<uint64_t> frameId{ 0 };
    std::atomic<int64_t> frameQpc{ 0 };
    int width = 0, height = 0;
    RECT monitorRect{};

    // Full-res CPU copy (BGRA), refreshed on demand (region crop or fallback).
    std::vector<uint8_t> cpu;
    uint64_t cpuFrameId = 0;
    int64_t cpuFrameQpc = 0;

    // GPU-scaled CPU copy from the last ff_capture_jpeg (BGRA, scaledW x scaledH).
    GpuScaler jpegScaler;
    std::vector<uint8_t> scaledCpu;
    int scaledW = 0, scaledH = 0;
    uint64_t scaledFrameId = 0;
    int64_t scaledFrameQpc = 0;

    // GPU-scaled thumbnail cache (gray8, thumbW x thumbH).
    GpuScaler thumbScaler;
    std::vector<uint8_t> thumbCache;
    int thumbW = 0, thumbH = 0;
    uint64_t thumbFrameId = 0;
};

Capture* g_cap = nullptr;
// Never destroyed: a release while the DLL unloads (COM already gone) crashed the process at exit.
winrt::com_ptr<IWICImagingFactory>& g_wic = *new winrt::com_ptr<IWICImagingFactory>();

struct MonitorList { std::vector<HMONITOR> list; };
BOOL CALLBACK enumMon(HMONITOR m, HDC, LPRECT, LPARAM p) {
    auto* ml = reinterpret_cast<MonitorList*>(p);
    MONITORINFO mi{ sizeof(mi) };
    GetMonitorInfoW(m, &mi);
    if (mi.dwFlags & MONITORINFOF_PRIMARY) ml->list.insert(ml->list.begin(), m);
    else ml->list.push_back(m);
    return TRUE;
}

void onFrame(Capture* c) {
    auto frame = c->pool.TryGetNextFrame();
    if (!frame) return;
    auto size = frame.ContentSize();
    auto access = frame.Surface().as<IDirect3DDxgiInterfaceAccess_>();
    winrt::com_ptr<ID3D11Texture2D> tex;
    access->GetInterface(winrt::guid_of<ID3D11Texture2D>(), tex.put_void());
    D3D11_TEXTURE2D_DESC desc{};
    tex->GetDesc(&desc);
    {
        std::lock_guard<std::mutex> l(c->mtx);
        if (!c->latest || int(desc.Width) != c->width || int(desc.Height) != c->height) {
            D3D11_TEXTURE2D_DESC d = desc;
            d.Usage = D3D11_USAGE_DEFAULT; d.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE; d.CPUAccessFlags = 0; d.MiscFlags = 0;
            c->latest = nullptr;
            c->device->CreateTexture2D(&d, nullptr, c->latest.put());
            d.Usage = D3D11_USAGE_STAGING; d.BindFlags = 0; d.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
            c->staging = nullptr;
            c->device->CreateTexture2D(&d, nullptr, c->staging.put());
            c->width = int(desc.Width); c->height = int(desc.Height);
        }
        c->context->CopyResource(c->latest.get(), tex.get());
        // Id and time change together with the texture (under the same lock), so a
        // copy never gets the pixels of one frame and the id of another.
        c->frameQpc.store(qpcNow());
        c->frameId.fetch_add(1);
    }
    if (size.Width != c->lastSize.Width || size.Height != c->lastSize.Height) {
        c->lastSize = size;
        c->pool.Recreate(c->winrtDevice, wgd::DirectXPixelFormat::B8G8R8A8UIntNormalized, 2, size);
    }
}

// Copies the latest GPU frame into c->cpu (BGRA, tightly packed). Returns copy time.
bool refreshCpu(Capture* c, double* copyMs) {
    int64_t t0 = qpcNow();
    uint64_t id = c->frameId.load();
    if (id == 0) { setError("no frame yet"); return false; }
    if (id == c->cpuFrameId && !c->cpu.empty()) { if (copyMs) *copyMs = 0; return true; }
    std::lock_guard<std::mutex> l(c->mtx);
    if (!c->latest || !c->staging) { setError("staging texture unavailable"); return false; }
    const uint64_t lockedId = c->frameId.load();
    const int64_t lockedQpc = c->frameQpc.load();
    c->context->CopyResource(c->staging.get(), c->latest.get());
    D3D11_MAPPED_SUBRESOURCE m{};
    HRESULT hr = c->context->Map(c->staging.get(), 0, D3D11_MAP_READ, 0, &m);
    if (FAILED(hr)) { setError("Map failed"); return false; }
    c->cpu.resize(size_t(c->width) * c->height * 4);
    for (int y = 0; y < c->height; ++y)
        memcpy(&c->cpu[size_t(y) * c->width * 4], (uint8_t*)m.pData + size_t(y) * m.RowPitch, size_t(c->width) * 4);
    c->context->Unmap(c->staging.get(), 0);
    c->cpuFrameId = lockedId;
    c->cpuFrameQpc = lockedQpc;
    if (copyMs) *copyMs = qpcMs(t0, qpcNow());
    return true;
}

bool encodeJpeg(const uint8_t* bgra, int w, int h, int quality, std::vector<uint8_t>& out) {
    winrt::com_ptr<IStream> stream;
    if (FAILED(CreateStreamOnHGlobal(nullptr, TRUE, stream.put()))) return false;
    winrt::com_ptr<IWICBitmapEncoder> enc;
    if (FAILED(g_wic->CreateEncoder(GUID_ContainerFormatJpeg, nullptr, enc.put()))) return false;
    enc->Initialize(stream.get(), WICBitmapEncoderNoCache);
    winrt::com_ptr<IWICBitmapFrameEncode> frame;
    winrt::com_ptr<IPropertyBag2> props;
    enc->CreateNewFrame(frame.put(), props.put());
    PROPBAG2 opt{}; opt.pstrName = const_cast<LPOLESTR>(L"ImageQuality");
    VARIANT v; VariantInit(&v); v.vt = VT_R4; v.fltVal = std::clamp(quality, 1, 100) / 100.0f;
    props->Write(1, &opt, &v);
    frame->Initialize(props.get());
    frame->SetSize(w, h);
    // WIC JPEG natively takes 24bpp BGR: pack BGRA->BGR directly to skip IWICFormatConverter overhead.
    WICPixelFormatGUID fmt = GUID_WICPixelFormat24bppBGR;
    frame->SetPixelFormat(&fmt);
    HRESULT hr;
    if (fmt == GUID_WICPixelFormat24bppBGR) {
        const size_t stride = (size_t(w) * 3 + 3) & ~size_t(3);
        static thread_local std::vector<uint8_t> bgr;
        bgr.resize(stride * size_t(h));
        for (int y = 0; y < h; ++y) {
            const uint8_t* s = bgra + size_t(y) * w * 4;
            uint8_t* d = bgr.data() + size_t(y) * stride;
            for (int x = 0; x < w; ++x, s += 4, d += 3) {
                d[0] = s[0]; d[1] = s[1]; d[2] = s[2];
            }
        }
        hr = frame->WritePixels(h, UINT(stride), UINT(stride * size_t(h)), bgr.data());
    } else if (fmt == GUID_WICPixelFormat32bppBGRA) {
        hr = frame->WritePixels(h, w * 4, UINT(size_t(w) * h * 4), const_cast<BYTE*>(bgra));
    } else {
        winrt::com_ptr<IWICBitmap> bmp;
        g_wic->CreateBitmapFromMemory(w, h, GUID_WICPixelFormat32bppBGRA, w * 4, UINT(size_t(w) * h * 4), const_cast<BYTE*>(bgra), bmp.put());
        winrt::com_ptr<IWICFormatConverter> conv;
        g_wic->CreateFormatConverter(conv.put());
        conv->Initialize(bmp.get(), fmt, WICBitmapDitherTypeNone, nullptr, 0, WICBitmapPaletteTypeCustom);
        hr = frame->WriteSource(conv.get(), nullptr);
    }
    if (FAILED(hr)) return false;
    frame->Commit(); enc->Commit();
    HGLOBAL hg = nullptr; GetHGlobalFromStream(stream.get(), &hg);
    STATSTG st{}; stream->Stat(&st, STATFLAG_NONAME);
    size_t n = size_t(st.cbSize.QuadPart);
    void* p = GlobalLock(hg);
    out.assign((uint8_t*)p, (uint8_t*)p + n);
    GlobalUnlock(hg);
    return true;
}

// Area-average downscale BGRA -> BGRA.
void downscale(const uint8_t* src, int sw, int sh, uint8_t* dst, int dw, int dh) {
    std::vector<int> x0(dw + 1);
    for (int x = 0; x <= dw; ++x) x0[x] = int(int64_t(x) * sw / dw);
    for (int y = 0; y < dh; ++y) {
        int ya = int(int64_t(y) * sh / dh), yb = std::max(ya + 1, int(int64_t(y + 1) * sh / dh));
        for (int x = 0; x < dw; ++x) {
            int xa = x0[x], xb = std::max(xa + 1, x0[x + 1]);
            uint32_t b = 0, g = 0, r = 0, n = 0;
            for (int yy = ya; yy < yb; ++yy) {
                const uint8_t* p = src + (size_t(yy) * sw + xa) * 4;
                for (int xx = xa; xx < xb; ++xx, p += 4) { b += p[0]; g += p[1]; r += p[2]; ++n; }
            }
            uint8_t* q = dst + (size_t(y) * dw + x) * 4;
            q[0] = uint8_t(b / n); q[1] = uint8_t(g / n); q[2] = uint8_t(r / n); q[3] = 255;
        }
    }
}

} // namespace

extern "C" {

FF_API int32_t ff_capture_start(int32_t monitorIndex) {
    try {
        try { winrt::init_apartment(winrt::apartment_type::multi_threaded); } catch (...) {}
        if (g_cap) ff_capture_stop();
        if (!wgc::GraphicsCaptureSession::IsSupported()) { setError("Windows.Graphics.Capture not supported"); return -1; }
        if (!g_wic) {
            if (FAILED(CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(g_wic.put())))) {
                setError("WIC factory failed"); return -2;
            }
        }
        auto* c = new Capture();
        UINT flags = D3D11_CREATE_DEVICE_BGRA_SUPPORT | D3D11_CREATE_DEVICE_VIDEO_SUPPORT;  // video: GPU NV12 + encoder
        HRESULT hr = D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, flags, nullptr, 0,
                                       D3D11_SDK_VERSION, c->device.put(), nullptr, c->context.put());
        if (FAILED(hr)) { setError("D3D11CreateDevice failed"); delete c; return -3; }
        if (auto mt = c->device.try_as<ID3D11Multithread>()) mt->SetMultithreadProtected(TRUE);
        auto dxgi = c->device.as<IDXGIDevice>();
        winrt::com_ptr<::IInspectable> insp;
        CreateDirect3D11DeviceFromDXGIDevice(dxgi.get(), insp.put());
        c->winrtDevice = insp.as<d3d::IDirect3DDevice>();

        MonitorList ml; EnumDisplayMonitors(nullptr, nullptr, enumMon, reinterpret_cast<LPARAM>(&ml));
        if (monitorIndex < 0 || monitorIndex >= int(ml.list.size())) { setError("bad monitor index"); delete c; return -4; }
        HMONITOR mon = ml.list[monitorIndex];
        MONITORINFO mi{ sizeof(mi) }; GetMonitorInfoW(mon, &mi); c->monitorRect = mi.rcMonitor;

        auto interop = winrt::get_activation_factory<wgc::GraphicsCaptureItem, IGraphicsCaptureItemInterop>();
        hr = interop->CreateForMonitor(mon, winrt::guid_of<wgc::GraphicsCaptureItem>(), winrt::put_abi(c->item));
        if (FAILED(hr)) { setError("CreateForMonitor failed"); delete c; return -5; }
        c->lastSize = c->item.Size();
        c->pool = wgc::Direct3D11CaptureFramePool::CreateFreeThreaded(
            c->winrtDevice, wgd::DirectXPixelFormat::B8G8R8A8UIntNormalized, 2, c->lastSize);
        c->token = c->pool.FrameArrived([c](auto&&, auto&&) { try { onFrame(c); } catch (...) {} });
        c->session = c->pool.CreateCaptureSession(c->item);
        try { c->session.IsCursorCaptureEnabled(true); } catch (...) {}
        // Windows 11: no yellow border, if the OS allows it for this app.
        try {
            if (winrt::Windows::Foundation::Metadata::ApiInformation::IsPropertyPresent(
                    L"Windows.Graphics.Capture.GraphicsCaptureSession", L"IsBorderRequired"))
                c->session.IsBorderRequired(false);
        } catch (...) {}
        c->session.StartCapture();
        g_cap = c;
        return 0;
    } catch (winrt::hresult_error const& e) {
        setError(winrt::to_string(e.message()));
        return -10;
    } catch (...) { setError("unknown error"); return -11; }
}

FF_API void ff_capture_stop(void) {
    if (!g_cap) return;
    try {
        g_cap->pool.FrameArrived(g_cap->token);
        g_cap->session.Close();
        g_cap->pool.Close();
    } catch (...) {}
    delete g_cap; g_cap = nullptr;
}

FF_API int32_t ff_capture_monitor_rect(int32_t* x, int32_t* y, int32_t* w, int32_t* h) {
    if (!g_cap) { setError("not started"); return -1; }
    *x = g_cap->monitorRect.left; *y = g_cap->monitorRect.top;
    *w = g_cap->monitorRect.right - g_cap->monitorRect.left;
    *h = g_cap->monitorRect.bottom - g_cap->monitorRect.top;
    return 0;
}

FF_API int32_t ff_capture_wait_first(int32_t timeoutMs) {
    if (!g_cap) { setError("not started"); return -1; }
    for (int i = 0; i < timeoutMs; i += 5) {
        if (g_cap->frameId.load() > 0) return 0;
        Sleep(5);
    }
    setError("timeout waiting for first frame");
    return -2;
}

FF_API uint64_t ff_capture_frame_id(void) { return g_cap ? g_cap->frameId.load() : 0; }

// Runs GPU downscale of c->latest to tw x th into c->thumbCache. Caller must hold c->mtx.
static bool captureThumbGpuLocked(Capture* c, int32_t tw, uint64_t lockedId) {
    int srcW = c->width, srcH = c->height;
    if (!c->latest || tw <= 0 || tw >= srcW || srcH <= 0) return false;
    int th = std::max(1, int(int64_t(srcH) * tw / std::max(1, srcW)));
    if (!c->thumbScaler.scaleToStaging(c->device.get(), c->context.get(), c->latest.get(), srcW, srcH, tw, th))
        return false;
    D3D11_MAPPED_SUBRESOURCE m{};
    if (FAILED(c->context->Map(c->thumbScaler.staging.get(), 0, D3D11_MAP_READ, 0, &m)))
        return false;
    c->thumbCache.resize(size_t(tw) * th);
    for (int y = 0; y < th; ++y) {
        const uint8_t* p = (uint8_t*)m.pData + size_t(y) * m.RowPitch;
        uint8_t* d = c->thumbCache.data() + size_t(y) * tw;
        for (int x = 0; x < tw; ++x, p += 4)
            d[x] = uint8_t((p[0] * 29u + p[1] * 150u + p[2] * 77u) >> 8);
    }
    c->context->Unmap(c->thumbScaler.staging.get(), 0);
    c->thumbW = tw; c->thumbH = th; c->thumbFrameId = lockedId;
    return true;
}

FF_API int32_t ff_capture_jpeg(int32_t maxWidth, int32_t quality, uint8_t** out, int32_t* outLen, ff_frame_info* info) {
    if (!g_cap) { setError("not started"); return -1; }
    Capture* c = g_cap;
    ff_frame_info fi{};
    uint64_t curId = c->frameId.load();
    if (curId == 0) { setError("no frame yet"); return -2; }

    int srcW = 0, srcH = 0, dw = 0, dh = 0;
    bool gpuUsed = false;
    {
        std::lock_guard<std::mutex> l(c->mtx);
        srcW = c->width; srcH = c->height;
        dw = srcW; dh = srcH;
        if (maxWidth > 0 && dw > maxWidth) { dw = maxWidth; dh = std::max(1, int(int64_t(srcH) * maxWidth / srcW)); }
        uint64_t lockedId = c->frameId.load();
        int64_t lockedQpc = c->frameQpc.load();
        if (lockedId == c->scaledFrameId && c->scaledW == dw && c->scaledH == dh && !c->scaledCpu.empty()) {
            fi.frame_id = c->scaledFrameId; fi.frame_qpc = c->scaledFrameQpc;
            fi.copy_ms = 0; fi.scale_ms = 0;
            gpuUsed = true;
        } else if (dw < srcW && c->latest && c->jpegScaler.scaleToStaging(c->device.get(), c->context.get(), c->latest.get(), srcW, srcH, dw, dh)) {
            int64_t t0 = qpcNow();
            D3D11_MAPPED_SUBRESOURCE m{};
            if (SUCCEEDED(c->context->Map(c->jpegScaler.staging.get(), 0, D3D11_MAP_READ, 0, &m))) {
                c->scaledCpu.resize(size_t(dw) * dh * 4);
                for (int y = 0; y < dh; ++y)
                    memcpy(&c->scaledCpu[size_t(y) * dw * 4], (uint8_t*)m.pData + size_t(y) * m.RowPitch, size_t(dw) * 4);
                c->context->Unmap(c->jpegScaler.staging.get(), 0);
                c->scaledW = dw; c->scaledH = dh;
                c->scaledFrameId = lockedId; c->scaledFrameQpc = lockedQpc;
                fi.frame_id = lockedId; fi.frame_qpc = lockedQpc;
                fi.copy_ms = qpcMs(t0, qpcNow());
                fi.scale_ms = 0;
                gpuUsed = true;
            }
        }
        // Build the 384 px freshness thumbnail from the exact same GPU frame & pipeline as ff_capture_thumb.
        if (gpuUsed && (c->thumbFrameId != fi.frame_id || c->thumbW != 384 || c->thumbCache.empty())) {
            captureThumbGpuLocked(c, 384, fi.frame_id);
        }
    }

    fi.src_width = srcW; fi.src_height = srcH;
    fi.out_width = dw; fi.out_height = dh;
    const uint8_t* src = nullptr;
    std::vector<uint8_t> scaled;
    if (gpuUsed) {
        src = c->scaledCpu.data();
    } else {
        if (!refreshCpu(c, &fi.copy_ms)) return -2;
        fi.frame_id = c->cpuFrameId; fi.frame_qpc = c->cpuFrameQpc;
        fi.src_width = c->width; fi.src_height = c->height;
        dw = c->width; dh = c->height;
        if (maxWidth > 0 && dw > maxWidth) { dw = maxWidth; dh = std::max(1, int(int64_t(c->height) * maxWidth / c->width)); }
        fi.out_width = dw; fi.out_height = dh;
        src = c->cpu.data();
        int64_t t0 = qpcNow();
        if (dw != c->width) {
            scaled.resize(size_t(dw) * dh * 4);
            downscale(c->cpu.data(), c->width, c->height, scaled.data(), dw, dh);
            src = scaled.data();
        }
        fi.scale_ms = qpcMs(t0, qpcNow());
    }

    int64_t t1 = qpcNow();
    std::vector<uint8_t> jpg;
    if (!encodeJpeg(src, dw, dh, quality, jpg)) { setError("JPEG encode failed"); return -3; }
    fi.encode_ms = qpcMs(t1, qpcNow());
    *out = (uint8_t*)malloc(jpg.size());
    memcpy(*out, jpg.data(), jpg.size());
    *outLen = int32_t(jpg.size());
    if (info) *info = fi;
    return 0;
}

FF_API int32_t ff_capture_jpeg_region(int32_t x, int32_t y, int32_t w, int32_t h, int32_t maxWidth, int32_t quality,
                                      uint8_t** out, int32_t* outLen, ff_frame_info* info) {
    if (!g_cap) { setError("not started"); return -1; }
    ff_frame_info fi{};
    if (!refreshCpu(g_cap, &fi.copy_ms)) return -2;
    Capture* c = g_cap;
    // Clip the region to the frame.
    int x0 = std::clamp(x, 0, c->width - 1), y0 = std::clamp(y, 0, c->height - 1);
    int x1 = std::clamp(x + w, x0 + 1, c->width), y1 = std::clamp(y + h, y0 + 1, c->height);
    int cw = x1 - x0, ch = y1 - y0;
    std::vector<uint8_t> crop(size_t(cw) * ch * 4);
    for (int yy = 0; yy < ch; ++yy)
        memcpy(&crop[size_t(yy) * cw * 4], &c->cpu[(size_t(y0 + yy) * c->width + x0) * 4], size_t(cw) * 4);
    int dw = cw, dh = ch;
    if (maxWidth > 0 && dw > maxWidth) { dw = maxWidth; dh = std::max(1, int(int64_t(ch) * maxWidth / cw)); }
    int64_t t0 = qpcNow();
    std::vector<uint8_t> scaled;
    const uint8_t* src = crop.data();
    if (dw != cw) { scaled.resize(size_t(dw) * dh * 4); downscale(crop.data(), cw, ch, scaled.data(), dw, dh); src = scaled.data(); }
    int64_t t1 = qpcNow();
    std::vector<uint8_t> jpg;
    if (!encodeJpeg(src, dw, dh, quality, jpg)) { setError("JPEG encode failed"); return -3; }
    fi.scale_ms = qpcMs(t0, t1); fi.encode_ms = qpcMs(t1, qpcNow());
    fi.frame_id = c->cpuFrameId; fi.frame_qpc = c->cpuFrameQpc;
    fi.src_width = cw; fi.src_height = ch; fi.out_width = dw; fi.out_height = dh;
    *out = (uint8_t*)malloc(jpg.size());
    memcpy(*out, jpg.data(), jpg.size());
    *outLen = int32_t(jpg.size());
    if (info) *info = fi;
    return 0;
}

static int32_t thumbFromBgra(const uint8_t* bgra, int sw, int sh, uint64_t fid, int32_t tw,
                             uint8_t* buf, int32_t bufLen, int32_t* outH, uint64_t* frameId);

FF_API int32_t ff_capture_thumb(int32_t tw, uint8_t* buf, int32_t bufLen, int32_t* outH, uint64_t* frameId) {
    if (!g_cap) { setError("not started"); return -1; }
    Capture* c = g_cap;
    uint64_t curId = c->frameId.load();
    if (curId == 0) { setError("no frame yet"); return -2; }
    {
        std::lock_guard<std::mutex> l(c->mtx);
        uint64_t lockedId = c->frameId.load();
        if (lockedId == c->thumbFrameId && c->thumbW == tw && !c->thumbCache.empty()) {
            if (int64_t(tw) * c->thumbH > bufLen) { setError("thumb buffer too small"); return -3; }
            memcpy(buf, c->thumbCache.data(), size_t(tw) * c->thumbH);
            *outH = c->thumbH;
            if (frameId) *frameId = c->thumbFrameId;
            return 0;
        }
        int srcW = c->width, srcH = c->height;
        int th = std::max(1, int(int64_t(srcH) * tw / std::max(1, srcW)));
        if (int64_t(tw) * th > bufLen) { setError("thumb buffer too small"); return -3; }
        if (captureThumbGpuLocked(c, tw, lockedId)) {
            memcpy(buf, c->thumbCache.data(), size_t(tw) * c->thumbH);
            *outH = c->thumbH;
            if (frameId) *frameId = c->thumbFrameId;
            return 0;
        }
    }
    if (!refreshCpu(c, nullptr)) return -2;
    return thumbFromBgra(c->cpu.data(), c->width, c->height, c->cpuFrameId, tw, buf, bufLen, outH, frameId);
}

// Thumbnail of the exact frame made by the last ff_capture_jpeg: same frame id, same GPU pipeline.
FF_API int32_t ff_capture_thumb_current(int32_t tw, uint8_t* buf, int32_t bufLen, int32_t* outH, uint64_t* frameId) {
    if (!g_cap) { setError("not started"); return -1; }
    Capture* c = g_cap;
    {
        std::lock_guard<std::mutex> l(c->mtx);
        if (c->scaledFrameId > 0 && c->scaledFrameId >= c->cpuFrameId &&
            c->thumbFrameId == c->scaledFrameId && c->thumbW == tw && !c->thumbCache.empty()) {
            if (int64_t(tw) * c->thumbH > bufLen) { setError("thumb buffer too small"); return -3; }
            memcpy(buf, c->thumbCache.data(), size_t(tw) * c->thumbH);
            *outH = c->thumbH;
            if (frameId) *frameId = c->thumbFrameId;
            return 0;
        }
    }
    if (c->scaledFrameId >= c->cpuFrameId && !c->scaledCpu.empty()) {
        return thumbFromBgra(c->scaledCpu.data(), c->scaledW, c->scaledH, c->scaledFrameId, tw, buf, bufLen, outH, frameId);
    }
    if (c->cpu.empty()) { setError("no CPU copy yet"); return -2; }
    return thumbFromBgra(c->cpu.data(), c->width, c->height, c->cpuFrameId, tw, buf, bufLen, outH, frameId);
}

static int32_t thumbFromBgra(const uint8_t* bgra, int sw, int sh, uint64_t fid, int32_t tw,
                             uint8_t* buf, int32_t bufLen, int32_t* outH, uint64_t* frameId) {
    int th = std::max(1, int(int64_t(sh) * tw / std::max(1, sw)));
    if (int64_t(tw) * th > bufLen) { setError("thumb buffer too small"); return -3; }
    const int step = sw > tw * 2 ? 2 : 1;
    for (int y = 0; y < th; ++y) {
        int ya = int(int64_t(y) * sh / th), yb = std::max(ya + 1, int(int64_t(y + 1) * sh / th));
        for (int x = 0; x < tw; ++x) {
            int xa = int(int64_t(x) * sw / tw), xb = std::max(xa + 1, int(int64_t(x + 1) * sw / tw));
            uint32_t s = 0, n = 0;
            for (int yy = ya; yy < yb; yy += step) {
                const uint8_t* p = &bgra[(size_t(yy) * sw + xa) * 4];
                for (int xx = xa; xx < xb; xx += step, p += 4 * step) { s += (p[0] * 29u + p[1] * 150u + p[2] * 77u) >> 8; ++n; }
            }
            buf[size_t(y) * tw + x] = uint8_t(s / std::max(1u, n));
        }
    }
    *outH = th;
    if (frameId) *frameId = fid;
    return 0;
}

// --- Monitors and preview pictures (model: Skydive sends other monitors as previews) ---

static int32_t ensureWic() {
    if (g_wic) return 0;
    try { winrt::init_apartment(winrt::apartment_type::multi_threaded); } catch (...) {}
    if (FAILED(CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(g_wic.put())))) {
        setError("WIC factory failed"); return -2;
    }
    return 0;
}

static int32_t encodeScaled(const uint8_t* bgra, int w, int h, int maxWidth, int quality,
                            uint8_t** out, int32_t* outLen, int32_t* outW, int32_t* outH) {
    if (int32_t r = ensureWic()) return r;
    int dw = w, dh = h;
    if (maxWidth > 0 && dw > maxWidth) { dw = maxWidth; dh = std::max(1, int(int64_t(h) * maxWidth / w)); }
    std::vector<uint8_t> scaled;
    const uint8_t* src = bgra;
    if (dw != w) {
        scaled.resize(size_t(dw) * dh * 4);
        downscale(bgra, w, h, scaled.data(), dw, dh);
        src = scaled.data();
    }
    std::vector<uint8_t> jpg;
    if (!encodeJpeg(src, dw, dh, quality, jpg)) { setError("JPEG encode failed"); return -3; }
    *out = (uint8_t*)malloc(jpg.size());
    memcpy(*out, jpg.data(), jpg.size());
    *outLen = int32_t(jpg.size());
    if (outW) *outW = dw;
    if (outH) *outH = dh;
    return 0;
}

FF_API int32_t ff_monitor_count(void) {
    MonitorList ml; EnumDisplayMonitors(nullptr, nullptr, enumMon, reinterpret_cast<LPARAM>(&ml));
    return int32_t(ml.list.size());
}

FF_API int32_t ff_monitor_rect_at(int32_t index, int32_t* x, int32_t* y, int32_t* w, int32_t* h) {
    MonitorList ml; EnumDisplayMonitors(nullptr, nullptr, enumMon, reinterpret_cast<LPARAM>(&ml));
    if (index < 0 || index >= int(ml.list.size())) { setError("bad monitor index"); return -4; }
    MONITORINFO mi{ sizeof(mi) }; GetMonitorInfoW(ml.list[index], &mi);
    *x = mi.rcMonitor.left; *y = mi.rcMonitor.top;
    *w = mi.rcMonitor.right - mi.rcMonitor.left; *h = mi.rcMonitor.bottom - mi.rcMonitor.top;
    return 0;
}

FF_API int32_t ff_encode_bgra_jpeg(const uint8_t* bgra, int32_t w, int32_t h, int32_t maxWidth, int32_t quality,
                                   uint8_t** out, int32_t* outLen, int32_t* outW, int32_t* outH) {
    if (!bgra || w <= 0 || h <= 0 || int64_t(w) * h > 16384LL * 16384LL) { setError("bad image size"); return -1; }
    return encodeScaled(bgra, w, h, maxWidth, quality, out, outLen, outW, outH);
}

FF_API int32_t ff_preview_monitor_jpeg(int32_t index, int32_t maxWidth, int32_t quality,
                                       uint8_t** out, int32_t* outLen, int32_t* outW, int32_t* outH) {
    int32_t x, y, w, h;
    if (int32_t r = ff_monitor_rect_at(index, &x, &y, &w, &h)) return r;
    int dw = w, dh = h;
    if (maxWidth > 0 && dw > maxWidth) { dw = maxWidth; dh = std::max(1, int(int64_t(h) * maxWidth / w)); }
    // GDI scales while copying: a small preview costs little, also for a 4K monitor.
    HDC screen = GetDC(nullptr);
    HDC mem = CreateCompatibleDC(screen);
    BITMAPINFO bi{}; bi.bmiHeader.biSize = sizeof(bi.bmiHeader);
    bi.bmiHeader.biWidth = dw; bi.bmiHeader.biHeight = -dh;  // top-down
    bi.bmiHeader.biPlanes = 1; bi.bmiHeader.biBitCount = 32; bi.bmiHeader.biCompression = BI_RGB;
    void* bits = nullptr;
    HBITMAP bmp = CreateDIBSection(mem, &bi, DIB_RGB_COLORS, &bits, nullptr, 0);
    int32_t r = 0;
    if (!bmp || !bits) { setError("CreateDIBSection failed"); r = -5; }
    else {
        HGDIOBJ old = SelectObject(mem, bmp);
        SetStretchBltMode(mem, HALFTONE); SetBrushOrgEx(mem, 0, 0, nullptr);
        if (!StretchBlt(mem, 0, 0, dw, dh, screen, x, y, w, h, SRCCOPY | CAPTUREBLT)) { setError("StretchBlt failed"); r = -6; }
        else {
            GdiFlush();
            auto* p = static_cast<uint8_t*>(bits);
            for (size_t i = 0; i < size_t(dw) * dh; ++i) p[i * 4 + 3] = 255;
            r = encodeScaled(p, dw, dh, 0, quality, out, outLen, outW, outH);
        }
        SelectObject(mem, old);
        DeleteObject(bmp);
    }
    DeleteDC(mem);
    ReleaseDC(nullptr, screen);
    return r;
}

// Decodes a JPEG into BGRA (tests: check what a preview really shows). Free *out with ff_free().
FF_API int32_t ff_decode_jpeg_bgra(const uint8_t* jpg, int32_t len, uint8_t** out, int32_t* w, int32_t* h) {
    if (int32_t r = ensureWic()) return r;
    if (!jpg || len <= 0) { setError("no data"); return -1; }
    winrt::com_ptr<IWICStream> stream;
    if (FAILED(g_wic->CreateStream(stream.put())) || FAILED(stream->InitializeFromMemory(const_cast<BYTE*>(jpg), DWORD(len)))) {
        setError("WIC stream failed"); return -2;
    }
    winrt::com_ptr<IWICBitmapDecoder> dec;
    if (FAILED(g_wic->CreateDecoderFromStream(stream.get(), nullptr, WICDecodeMetadataCacheOnDemand, dec.put()))) { setError("not a picture"); return -3; }
    winrt::com_ptr<IWICBitmapFrameDecode> frame;
    if (FAILED(dec->GetFrame(0, frame.put()))) { setError("no frame"); return -3; }
    winrt::com_ptr<IWICFormatConverter> conv;
    g_wic->CreateFormatConverter(conv.put());
    if (FAILED(conv->Initialize(frame.get(), GUID_WICPixelFormat32bppBGRA, WICBitmapDitherTypeNone, nullptr, 0, WICBitmapPaletteTypeCustom))) {
        setError("convert failed"); return -4;
    }
    UINT fw = 0, fh = 0; conv->GetSize(&fw, &fh);
    size_t n = size_t(fw) * fh * 4;
    *out = (uint8_t*)malloc(n);
    if (FAILED(conv->CopyPixels(nullptr, fw * 4, UINT(n), *out))) { free(*out); *out = nullptr; setError("copy failed"); return -5; }
    *w = int32_t(fw); *h = int32_t(fh);
    return 0;
}

FF_API void ff_free(void* p) { free(p); }

FF_API void ff_timer_begin(void) { timeBeginPeriod(1); }
FF_API void ff_timer_end(void) { timeEndPeriod(1); }

FF_API const char* ff_last_error(void) {
    static thread_local std::string copy;
    std::lock_guard<std::mutex> l(g_errMutex);
    copy = g_lastError;
    return copy.c_str();
}

FF_API int32_t ff_capture_save_jpeg(const char* path, int32_t maxWidth, int32_t quality) {
    uint8_t* data = nullptr; int32_t len = 0; ff_frame_info fi{};
    int32_t r = ff_capture_jpeg(maxWidth, quality, &data, &len, &fi);
    if (r != 0) return r;
    FILE* f = nullptr;
    fopen_s(&f, path, "wb");
    if (!f) { ff_free(data); setError("cannot open file"); return -4; }
    fwrite(data, 1, len, f); fclose(f); ff_free(data);
    return 0;
}

} // extern "C"

// ---------------------------------------------------------------------------
// Video path (model of chapter 7.3 step 7): latest WGC frame -> GPU video
// processor (scale + BGRA->NV12) -> Media Foundation hardware H.264 encoder.
// Local measurement only: nothing is sent anywhere.
// ---------------------------------------------------------------------------
namespace {

double median(std::vector<double> v) {
    if (v.empty()) return 0;
    std::sort(v.begin(), v.end());
    return v[v.size() / 2];
}

void setCodecU32(ICodecAPI* api, const GUID& g, UINT32 v) {
    if (!api) return;
    VARIANT var; VariantInit(&var); var.vt = VT_UI4; var.ulVal = v;
    api->SetValue(&g, &var);
}

} // namespace

extern "C" {

FF_API int32_t ff_video_benchmark(int32_t width, int32_t fps, int32_t seconds, int32_t kbps,
                                  const char* outPath, ff_video_stats* st) {
    if (!g_cap || g_cap->frameId.load() == 0) { setError("capture not running"); return -1; }
    if (!st) return -2;
    *st = ff_video_stats{};
    Capture* c = g_cap;
    int srcW, srcH;
    { std::lock_guard<std::mutex> l(c->mtx); srcW = c->width; srcH = c->height; }
    int outW = (std::min(width, srcW) + 15) / 16 * 16;
    int outH = (int(double(outW) * srcH / srcW) + 15) / 16 * 16;
    st->width = outW; st->height = outH;
    HRESULT hr = MFStartup(MF_VERSION, MFSTARTUP_LITE);
    if (FAILED(hr)) { setError("MFStartup failed"); return -3; }
    struct MfGuard { ~MfGuard() { MFShutdown(); } } mfGuard;

    // --- GPU video processor: scale + convert to NV12 ---------------------
    auto vdev = c->device.try_as<ID3D11VideoDevice>();
    auto vctx = c->context.try_as<ID3D11VideoContext>();
    if (!vdev || !vctx) { setError("no D3D11 video support"); return -4; }
    D3D11_VIDEO_PROCESSOR_CONTENT_DESC cd{};
    cd.InputFrameFormat = D3D11_VIDEO_FRAME_FORMAT_PROGRESSIVE;
    cd.InputFrameRate = { UINT(fps), 1 }; cd.InputWidth = srcW; cd.InputHeight = srcH;
    cd.OutputFrameRate = { UINT(fps), 1 }; cd.OutputWidth = outW; cd.OutputHeight = outH;
    cd.Usage = D3D11_VIDEO_USAGE_OPTIMAL_SPEED;
    winrt::com_ptr<ID3D11VideoProcessorEnumerator> venum;
    winrt::com_ptr<ID3D11VideoProcessor> vp;
    if (FAILED(vdev->CreateVideoProcessorEnumerator(&cd, venum.put())) ||
        FAILED(vdev->CreateVideoProcessor(venum.get(), 0, vp.put()))) { setError("video processor failed"); return -5; }

    D3D11_TEXTURE2D_DESC sd{};
    sd.Width = srcW; sd.Height = srcH; sd.MipLevels = 1; sd.ArraySize = 1;
    sd.Format = DXGI_FORMAT_B8G8R8A8_UNORM; sd.SampleDesc.Count = 1; sd.Usage = D3D11_USAGE_DEFAULT;
    sd.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    winrt::com_ptr<ID3D11Texture2D> srcTex;
    if (FAILED(c->device->CreateTexture2D(&sd, nullptr, srcTex.put()))) { setError("source texture failed"); return -6; }
    D3D11_VIDEO_PROCESSOR_INPUT_VIEW_DESC ivd{}; ivd.ViewDimension = D3D11_VPIV_DIMENSION_TEXTURE2D;
    winrt::com_ptr<ID3D11VideoProcessorInputView> inView;
    if (FAILED(vdev->CreateVideoProcessorInputView(srcTex.get(), venum.get(), &ivd, inView.put()))) { setError("input view failed"); return -7; }

    const int ring = 8;
    std::vector<winrt::com_ptr<ID3D11Texture2D>> nv12(ring);
    std::vector<winrt::com_ptr<ID3D11VideoProcessorOutputView>> outViews(ring);
    D3D11_TEXTURE2D_DESC nd = sd;
    nd.Width = outW; nd.Height = outH; nd.Format = DXGI_FORMAT_NV12; nd.BindFlags = D3D11_BIND_RENDER_TARGET;
    D3D11_VIDEO_PROCESSOR_OUTPUT_VIEW_DESC ovd{}; ovd.ViewDimension = D3D11_VPOV_DIMENSION_TEXTURE2D;
    for (int i = 0; i < ring; ++i) {
        if (FAILED(c->device->CreateTexture2D(&nd, nullptr, nv12[i].put())) ||
            FAILED(vdev->CreateVideoProcessorOutputView(nv12[i].get(), venum.get(), &ovd, outViews[i].put()))) {
            setError("NV12 texture failed"); return -8;
        }
    }
    RECT srcR{ 0, 0, srcW, srcH }, dstR{ 0, 0, outW, outH };
    D3D11_VIDEO_PROCESSOR_COLOR_SPACE inCs{}; inCs.RGB_Range = 0;                     // full range RGB
    D3D11_VIDEO_PROCESSOR_COLOR_SPACE outCs{}; outCs.YCbCr_Matrix = 1;              // BT.709
    outCs.Nominal_Range = D3D11_VIDEO_PROCESSOR_NOMINAL_RANGE_16_235;
    vctx->VideoProcessorSetStreamColorSpace(vp.get(), 0, &inCs);
    vctx->VideoProcessorSetOutputColorSpace(vp.get(), &outCs);
    vctx->VideoProcessorSetStreamSourceRect(vp.get(), 0, TRUE, &srcR);
    vctx->VideoProcessorSetStreamDestRect(vp.get(), 0, TRUE, &dstR);
    vctx->VideoProcessorSetOutputTargetRect(vp.get(), TRUE, &dstR);
    vctx->VideoProcessorSetStreamFrameFormat(vp.get(), 0, D3D11_VIDEO_FRAME_FORMAT_PROGRESSIVE);
    D3D11_QUERY_DESC qd{ D3D11_QUERY_EVENT, 0 };
    winrt::com_ptr<ID3D11Query> doneQuery;
    c->device->CreateQuery(&qd, doneQuery.put());

    // --- Hardware H.264 encoder -------------------------------------------
    MFT_REGISTER_TYPE_INFO inInfo{ MFMediaType_Video, MFVideoFormat_NV12 };
    MFT_REGISTER_TYPE_INFO outInfo{ MFMediaType_Video, MFVideoFormat_H264 };
    IMFActivate** acts = nullptr; UINT32 nActs = 0;
    hr = MFTEnumEx(MFT_CATEGORY_VIDEO_ENCODER, MFT_ENUM_FLAG_HARDWARE | MFT_ENUM_FLAG_SORTANDFILTER,
                   &inInfo, &outInfo, &acts, &nActs);
    if (FAILED(hr) || nActs == 0) { setError("no hardware H.264 encoder found"); return -9; }
    {
        WCHAR* name = nullptr; UINT32 len = 0;
        if (SUCCEEDED(acts[0]->GetAllocatedString(MFT_FRIENDLY_NAME_Attribute, &name, &len))) {
            WideCharToMultiByte(CP_UTF8, 0, name, -1, st->encoder_name, sizeof(st->encoder_name) - 1, nullptr, nullptr);
            CoTaskMemFree(name);
        }
    }
    winrt::com_ptr<IMFTransform> mft;
    hr = acts[0]->ActivateObject(IID_PPV_ARGS(mft.put()));
    for (UINT32 i = 0; i < nActs; ++i) acts[i]->Release();
    CoTaskMemFree(acts);
    if (FAILED(hr)) { setError("encoder activation failed"); return -10; }
    struct Shutdown {
        IMFTransform* m;
        ~Shutdown() { IMFShutdown* sh = nullptr; if (m && SUCCEEDED(m->QueryInterface(IID_PPV_ARGS(&sh)))) { sh->Shutdown(); sh->Release(); } }
    } shutdownGuard{ mft.get() };

    winrt::com_ptr<IMFAttributes> attrs;
    if (SUCCEEDED(mft->GetAttributes(attrs.put()))) {
        attrs->SetUINT32(MF_TRANSFORM_ASYNC_UNLOCK, TRUE);
        attrs->SetUINT32(MF_LOW_LATENCY, TRUE);
    }
    UINT resetToken = 0;
    winrt::com_ptr<IMFDXGIDeviceManager> mgr;
    if (FAILED(MFCreateDXGIDeviceManager(&resetToken, mgr.put())) || FAILED(mgr->ResetDevice(c->device.get(), resetToken)) ||
        FAILED(mft->ProcessMessage(MFT_MESSAGE_SET_D3D_MANAGER, ULONG_PTR(mgr.get())))) {
        setError("D3D manager for encoder failed"); return -11;
    }
    auto codec = mft.try_as<ICodecAPI>();
    setCodecU32(codec.get(), CODECAPI_AVLowLatencyMode, 1);
    setCodecU32(codec.get(), CODECAPI_AVEncCommonRateControlMode, eAVEncCommonRateControlMode_CBR);
    setCodecU32(codec.get(), CODECAPI_AVEncCommonMeanBitRate, UINT32(kbps) * 1000);
    setCodecU32(codec.get(), CODECAPI_AVEncMPVGOPSize, UINT32(fps) * 2);
    setCodecU32(codec.get(), CODECAPI_AVEncMPVDefaultBPictureCount, 0);

    winrt::com_ptr<IMFMediaType> outType, inType;
    MFCreateMediaType(outType.put());
    outType->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
    outType->SetGUID(MF_MT_SUBTYPE, MFVideoFormat_H264);
    outType->SetUINT32(MF_MT_AVG_BITRATE, UINT32(kbps) * 1000);
    MFSetAttributeSize(outType.get(), MF_MT_FRAME_SIZE, outW, outH);
    MFSetAttributeRatio(outType.get(), MF_MT_FRAME_RATE, fps, 1);
    MFSetAttributeRatio(outType.get(), MF_MT_PIXEL_ASPECT_RATIO, 1, 1);
    outType->SetUINT32(MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
    outType->SetUINT32(MF_MT_MPEG2_PROFILE, eAVEncH264VProfile_Base);
    if (FAILED(hr = mft->SetOutputType(0, outType.get(), 0))) { setError("SetOutputType failed"); return -12; }
    MFCreateMediaType(inType.put());
    inType->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
    inType->SetGUID(MF_MT_SUBTYPE, MFVideoFormat_NV12);
    MFSetAttributeSize(inType.get(), MF_MT_FRAME_SIZE, outW, outH);
    MFSetAttributeRatio(inType.get(), MF_MT_FRAME_RATE, fps, 1);
    MFSetAttributeRatio(inType.get(), MF_MT_PIXEL_ASPECT_RATIO, 1, 1);
    inType->SetUINT32(MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
    if (FAILED(hr = mft->SetInputType(0, inType.get(), 0))) { setError("SetInputType failed"); return -13; }
    MFT_OUTPUT_STREAM_INFO osi{};
    mft->GetOutputStreamInfo(0, &osi);
    bool mftAllocates = (osi.dwFlags & (MFT_OUTPUT_STREAM_PROVIDES_SAMPLES | MFT_OUTPUT_STREAM_CAN_PROVIDE_SAMPLES)) != 0;
    auto events = mft.try_as<IMFMediaEventGenerator>();
    if (!events) { setError("encoder is not asynchronous"); return -14; }
    mft->ProcessMessage(MFT_MESSAGE_COMMAND_FLUSH, 0);
    mft->ProcessMessage(MFT_MESSAGE_NOTIFY_BEGIN_STREAMING, 0);
    mft->ProcessMessage(MFT_MESSAGE_NOTIFY_START_OF_STREAM, 0);

    FILE* f = nullptr;
    if (outPath && *outPath) fopen_s(&f, outPath, "wb");

    const LONGLONG frameDur = 10'000'000LL / fps;
    std::vector<int64_t> submitQpc;
    std::vector<double> convertMs, encodeMs;
    timeBeginPeriod(1);   // 1 ms sleep steps, only during this measurement
    struct TimerGuard { ~TimerGuard() { timeEndPeriod(1); } } timerGuard;
    int64_t t0 = qpcNow();
    int needInput = 0, total = fps * seconds, next = 0;
    bool draining = false, done = false;
    int64_t drainStart = 0;

    auto drainOutput = [&]() -> bool {
        MFT_OUTPUT_DATA_BUFFER ob{};
        winrt::com_ptr<IMFSample> own;
        if (!mftAllocates) {
            MFCreateSample(own.put());
            winrt::com_ptr<IMFMediaBuffer> b;
            MFCreateMemoryBuffer(std::max<DWORD>(osi.cbSize, outW * outH), b.put());
            own->AddBuffer(b.get());
            ob.pSample = own.get();
        }
        DWORD status = 0;
        HRESULT r = mft->ProcessOutput(0, 1, &ob, &status);
        if (r == MF_E_TRANSFORM_STREAM_CHANGE) {
            winrt::com_ptr<IMFMediaType> t;
            if (SUCCEEDED(mft->GetOutputAvailableType(0, 0, t.put()))) mft->SetOutputType(0, t.get(), 0);
            if (ob.pEvents) ob.pEvents->Release();
            return true;
        }
        if (FAILED(r)) { if (ob.pEvents) ob.pEvents->Release(); return false; }
        IMFSample* s = ob.pSample;
        LONGLONG time = 0; s->GetSampleTime(&time);
        size_t idx = size_t((time + frameDur / 2) / frameDur);
        if (idx < submitQpc.size()) {
            double ms = qpcMs(submitQpc[idx], qpcNow());
            encodeMs.push_back(ms);
            if (st->frames_out == 0) st->first_output_ms = qpcMs(t0, qpcNow());
        }
        if (MFGetAttributeUINT32(s, MFSampleExtension_CleanPoint, 0)) st->keyframes++;
        winrt::com_ptr<IMFMediaBuffer> buf;
        if (SUCCEEDED(s->ConvertToContiguousBuffer(buf.put()))) {
            BYTE* p = nullptr; DWORD len = 0;
            if (SUCCEEDED(buf->Lock(&p, nullptr, &len))) {
                st->bytes += len;
                if (f) fwrite(p, 1, len, f);
                buf->Unlock();
            }
        }
        st->frames_out++;
        if (mftAllocates && ob.pSample) ob.pSample->Release();
        if (ob.pEvents) ob.pEvents->Release();
        return true;
    };

    while (!done) {
        // Handle all pending encoder events without blocking.
        while (true) {
            winrt::com_ptr<IMFMediaEvent> ev;
            HRESULT r = events->GetEvent(MF_EVENT_FLAG_NO_WAIT, ev.put());
            if (r == MF_E_NO_EVENTS_AVAILABLE) break;
            if (FAILED(r)) { setError("encoder event failed"); done = true; break; }
            MediaEventType type = MEUnknown; ev->GetType(&type);
            if (type == METransformNeedInput) needInput++;
            else if (type == METransformHaveOutput) { if (!drainOutput()) { setError("ProcessOutput failed"); done = true; break; } }
            else if (type == METransformDrainComplete) { done = true; break; }
        }
        if (done) break;
        if (draining) {
            if (qpcMs(drainStart, qpcNow()) > 2000) break;   // encoder never reported "drain complete"
            Sleep(1);
            continue;
        }
        if (next >= total) {
            mft->ProcessMessage(MFT_MESSAGE_NOTIFY_END_OF_STREAM, 0);
            mft->ProcessMessage(MFT_MESSAGE_COMMAND_DRAIN, 0);
            draining = true;
            drainStart = qpcNow();
            continue;
        }
        // Frame clock: frame "next" is due at t0 + next/fps.
        double due = 1000.0 * next / fps, now = qpcMs(t0, qpcNow());
        if (now < due) { Sleep(1); continue; }   // poll the encoder about every 1 ms
        if (needInput == 0) { st->frames_dropped++; next++; submitQpc.push_back(0); continue; }

        int64_t c0 = qpcNow();
        int slot = next % ring;
        {
            std::lock_guard<std::mutex> l(c->mtx);
            c->context->CopyResource(srcTex.get(), c->latest.get());
            D3D11_VIDEO_PROCESSOR_STREAM vs{}; vs.Enable = TRUE; vs.pInputSurface = inView.get();
            vctx->VideoProcessorBlt(vp.get(), outViews[slot].get(), 0, 1, &vs);
            c->context->End(doneQuery.get());
            c->context->Flush();
        }
        while (c->context->GetData(doneQuery.get(), nullptr, 0, 0) == S_FALSE) YieldProcessor();
        convertMs.push_back(qpcMs(c0, qpcNow()));

        winrt::com_ptr<IMFMediaBuffer> mb;
        winrt::com_ptr<IMFSample> sample;
        MFCreateDXGISurfaceBuffer(__uuidof(ID3D11Texture2D), nv12[slot].get(), 0, FALSE, mb.put());
        if (auto b2 = mb.try_as<IMF2DBuffer>()) { DWORD l = 0; b2->GetContiguousLength(&l); mb->SetCurrentLength(l); }
        MFCreateSample(sample.put());
        sample->AddBuffer(mb.get());
        sample->SetSampleTime(next * frameDur);
        sample->SetSampleDuration(frameDur);
        submitQpc.push_back(qpcNow());
        if (FAILED(mft->ProcessInput(0, sample.get(), 0))) { setError("ProcessInput failed"); break; }
        needInput--;
        st->frames_in++;
        next++;
    }
    if (f) fclose(f);
    st->convert_ms_median = median(convertMs);
    st->encode_ms_median = median(encodeMs);
    st->encode_ms_max = encodeMs.empty() ? 0 : *std::max_element(encodeMs.begin(), encodeMs.end());
    st->wall_ms = qpcMs(t0, qpcNow());
    mft->ProcessMessage(MFT_MESSAGE_NOTIFY_END_STREAMING, 0);
    return st->frames_out > 0 ? 0 : -15;
}

} // extern "C"
