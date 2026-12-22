// Filament renderer for the carrot cluster HUD 3D view (carrot HUD, 2026-12-21). A separate process, so a crash or
// hang here never takes the HUD down. stdin: scene messages; stdout: one reply per message; pixels: shared file.
// Exits when stdin closes. usage: filament_hud <shm file> <width> <height> <asset dir> <bolt.obj>
#include <unistd.h>
#include <algorithm>
#include <array>
#include <cmath>
#include <filament/Engine.h>
#include <filament/Renderer.h>
#include <filament/Scene.h>
#include <filament/View.h>
#include <filament/Camera.h>
#include <filament/SwapChain.h>
#include <filament/Viewport.h>
#include <filament/VertexBuffer.h>
#include <filament/IndexBuffer.h>
#include <filament/RenderableManager.h>
#include <filament/TransformManager.h>
#include <filament/LightManager.h>
#include <filament/IndirectLight.h>
#include <filament/Texture.h>
#include <filament/ColorGrading.h>
#include <filament/ToneMapper.h>
#include <filament/Material.h>
#include <filament/MaterialInstance.h>
#include <geometry/SurfaceOrientation.h>
#include <backend/PixelBufferDescriptor.h>
#include <backend/platforms/PlatformEGLHeadless.h>
#include <utils/EntityManager.h>
#include <math/mat4.h>
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <gbm.h>
#include <fcntl.h>
#include <sys/mman.h>
#include <cstring>
#include <chrono>
#include <cstdio>
#include <fstream>
#include <map>
#include <sstream>
#include <string>
#include <vector>
using namespace filament;
using namespace filament::math;
using utils::Entity;

struct PlatformGbm : public backend::PlatformEGLHeadless {
    bool ok = false;
    PlatformGbm() {
        int fd = open("/dev/dri/renderD128", O_RDWR | O_CLOEXEC);
        gbm_device* gbm = fd < 0 ? nullptr : gbm_create_device(fd);
        if (!gbm) return;
        auto getPD = (PFNEGLGETPLATFORMDISPLAYEXTPROC)eglGetProcAddress("eglGetPlatformDisplayEXT");
        EGLDisplay d = getPD ? getPD(EGL_PLATFORM_GBM_KHR, gbm, nullptr) : EGL_NO_DISPLAY;
        if (d == EGL_NO_DISPLAY) d = eglGetDisplay((EGLNativeDisplayType)gbm);
        EGLint a, b;
        if (d == EGL_NO_DISPLAY || !eglInitialize(d, &a, &b)) return;
        setEglDisplay(d); ok = true;
    }
};

static Engine* E;
struct Mesh { VertexBuffer* vb; IndexBuffer* ib; size_t n; Box box; };

static Mesh makeMesh(const std::vector<float3>& p, const std::vector<float3>& n) {
    auto* pos = new std::vector<float3>(p);
    auto* q = new std::vector<short4>(p.size());
    auto* so = geometry::SurfaceOrientation::Builder().vertexCount(p.size()).normals(n.data()).build();
    so->getQuats(q->data(), q->size()); delete so;
    auto* ix = new std::vector<uint32_t>(p.size());
    float3 lo(1e9f), hi(-1e9f);
    for (size_t i = 0; i < p.size(); i++) { (*ix)[i] = i; lo = min(lo, p[i]); hi = max(hi, p[i]); }
    Mesh m; m.n = p.size(); m.box.set(lo, hi + float3(0.001f));
    m.vb = VertexBuffer::Builder().vertexCount(p.size()).bufferCount(2)
        .attribute(VertexAttribute::POSITION, 0, VertexBuffer::AttributeType::FLOAT3)
        .attribute(VertexAttribute::TANGENTS, 1, VertexBuffer::AttributeType::SHORT4).normalized(VertexAttribute::TANGENTS).build(*E);
    m.vb->setBufferAt(*E, 0, {pos->data(), pos->size() * sizeof(float3)});
    m.vb->setBufferAt(*E, 1, {q->data(), q->size() * sizeof(short4)});
    m.ib = IndexBuffer::Builder().indexCount(p.size()).bufferType(IndexBuffer::IndexType::UINT).build(*E);
    m.ib->setBuffer(*E, {ix->data(), ix->size() * 4});
    return m;
}

static std::map<std::string, Mesh> loadObj(const char* path, float3 scale) {
    std::ifstream f(path); std::string line, mtl = "x";
    std::vector<float3> v; struct Tri { int i[3]; std::string m; float3 n; }; std::vector<Tri> tris;
    while (std::getline(f, line)) {
        std::istringstream s(line); std::string k; s >> k;
        if (k == "v") { float3 a; s >> a.x >> a.y >> a.z; v.push_back(a * scale); }
        else if (k == "usemtl") s >> mtl;
        else if (k == "f") {
            std::vector<int> id; std::string t; while (s >> t) id.push_back(atoi(t.c_str()) - 1);
            for (size_t j = 1; j + 1 < id.size(); j++) {
                Tri r{{id[0], id[j], id[j + 1]}, mtl, {}};
                r.n = cross(v[r.i[1]] - v[r.i[0]], v[r.i[2]] - v[r.i[0]]);
                if (length(r.n) > 1e-9f) tris.push_back(r);
            }
        }
    }
    auto key = [&](int i) { int3 q(round(v[i] * 2000.0f)); return std::array<int, 3>{q.x, q.y, q.z}; };
    std::map<std::array<int, 3>, std::vector<float3>> near;
    for (auto& t : tris) for (int i : t.i) near[key(i)].push_back(t.n);
    std::map<std::string, std::pair<std::vector<float3>, std::vector<float3>>> parts;
    for (auto& t : tris) for (int i : t.i) {
        float3 u = normalize(t.n), sum(0.0f);
        for (auto& o : near[key(i)]) if (dot(normalize(o), u) > 0.72f) sum += o;
        parts[t.m].first.push_back(v[i]); parts[t.m].second.push_back(normalize(sum));
    }
    std::map<std::string, Mesh> out;
    for (auto& [m, pn] : parts) out[m] = makeMesh(pn.first, pn.second);
    fprintf(stderr, "obj verts %zu tris %zu materials %zu\n", v.size(), tris.size(), out.size());
    return out;
}

static float ss(float a, float b, float x) { x = clamp((x - a) / (b - a), 0.0f, 1.0f); return x * x * (3 - 2 * x); }
// Studio: dark floor, bright horizon, soft ceiling with an overhead light strip. Symmetric in x and y.
static float3 env(float3 d, float blur) {
    float g = ss(-0.12f - blur, 0.10f + blur, d.z);
    float up = 0.95f - 0.45f * ss(0.0f, 0.8f, d.z);
    float strip = ss(0.62f - blur, 0.80f + blur * 0.3f, d.z) * (1 - ss(0.22f, 0.36f + blur, std::abs(d.x)));
    float v = 0.10f * (1 - g) + up * g + 2.2f * strip;
    return float3(v * 0.97f, v * 0.99f, v * 1.03f);
}
static float3 faceDir(int f, float s, float t) {
    switch (f) { case 0: return normalize(float3(1, -t, -s)); case 1: return normalize(float3(-1, -t, s));
        case 2: return normalize(float3(s, 1, t)); case 3: return normalize(float3(s, -1, -t));
        case 4: return normalize(float3(s, -t, 1)); default: return normalize(float3(-s, -t, -1)); }
}
static IndirectLight* makeIbl(float intensity) {
    const int S = 64, L = 4;
    Texture* t = Texture::Builder().width(S).height(S).levels(L).sampler(Texture::Sampler::SAMPLER_CUBEMAP)
        .format(Texture::InternalFormat::R11F_G11F_B10F).build(*E);
    for (int l = 0; l < L; l++) {
        int n = S >> l; auto* px = new std::vector<float3>(n * n * 6);
        for (int f = 0; f < 6; f++) for (int y = 0; y < n; y++) for (int x = 0; x < n; x++)
            (*px)[(f * n + y) * n + x] = env(faceDir(f, (x + .5f) / n * 2 - 1, (y + .5f) / n * 2 - 1), 0.3f * l);
        t->setImage(*E, l, 0, 0, 0, n, n, 6, Texture::PixelBufferDescriptor(px->data(), px->size() * 12,
            Texture::Format::RGB, Texture::Type::FLOAT));
    }
    float3 sh[9] = {}; const int N = 64; float wsum = 0;
    for (int i = 0; i < N; i++) for (int j = 0; j < 2 * N; j++) {
        float th = (i + .5f) / N * (float)M_PI, ph = (j + .5f) / N * (float)M_PI, w = std::sin(th);
        float3 d(std::sin(th) * std::cos(ph), std::sin(th) * std::sin(ph), std::cos(th)); float3 c = env(d, 0) * w; wsum += w;
        sh[0] += c * 0.282095f; sh[2] += c * 0.488603f * d.z; sh[6] += c * 0.315392f * (3 * d.z * d.z - 1);
        sh[8] += c * 0.546274f * (d.x * d.x - d.y * d.y);
    }
    for (auto& c : sh) c *= 4 * (float)M_PI / wsum;
    return IndirectLight::Builder().reflections(t).radiance(3, sh).intensity(intensity).build(*E);
}
static Material* loadMat(const char* p) {
    std::ifstream f(p, std::ios::binary); std::string s((std::istreambuf_iterator<char>(f)), {});
    return Material::Builder().package(s.data(), s.size()).build(*E);
}
static Entity place(Scene* sc, const Mesh& m, MaterialInstance* mi, float3 at, bool cast) {
    Entity e = utils::EntityManager::get().create();
    RenderableManager::Builder(1).boundingBox(m.box).material(0, mi)
        .geometry(0, RenderableManager::PrimitiveType::TRIANGLES, m.vb, m.ib, 0, m.n)
        .castShadows(cast).receiveShadows(true).build(*E, e);
    auto& tm = E->getTransformManager(); tm.setTransform(tm.getInstance(e), mat4f::translation(at));
    sc->addEntity(e); return e;
}

struct Header { float eye[3], target[3], fovy, aspect, l, r, b, t, travel, shiftX, dark; uint32_t nStrips, nCars; };
struct StripHead { float xOff; uint32_t rgba; uint32_t count; uint32_t kind; };   // kind 0 road, 1 HUD colour strip
struct Car { float x, y, z, rx, ry, fx, fy, w, l, h; };
struct Reply { uint32_t status; float ms; };
struct CV { float3 p; uint32_t c; };
static const size_t MAX_V = 90000, MAX_CARS = 8, MAX_MSG = 4u << 20;

static bool readAll(void* d, size_t n) {
    char* p = (char*)d;
    while (n) { ssize_t k = read(0, p, n); if (k <= 0) return false; p += k; n -= k; }
    return true;
}

int main(int argc, char** argv) {
    if (argc < 6) return 2;
    int out = dup(1); dup2(2, 1);      // libraries print to stdout; keep the reply channel clean
    const uint32_t W = atoi(argv[2]), H = atoi(argv[3]);
    if (W < 16 || H < 16 || W > 4096 || H > 4096) return 2;
    int fd = open(argv[1], O_RDWR); if (fd < 0) return 3;
    void* shm = mmap(nullptr, size_t(W) * H * 4, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0); if (shm == MAP_FAILED) return 3;
    std::string dir = argv[4];
    auto* pf = new PlatformGbm(); if (!pf->ok) return 4;
    E = Engine::Builder().backend(Engine::Backend::OPENGL).platform(pf).build(); if (!E) return 4;
    SwapChain* sc = E->createSwapChain(W, H, SwapChain::CONFIG_TRANSPARENT);
    Renderer* R = E->createRenderer(); Scene* S = E->createScene(); View* V = E->createView();
    Camera* cam = E->createCamera(utils::EntityManager::get().create()); cam->setExposure(1.0f);
    V->setCamera(cam); V->setScene(S); V->setViewport({0, 0, W, H}); V->setBlendMode(BlendMode::TRANSLUCENT);
    LinearToneMapper tone;   // keeps the HUD colours exact
    V->setColorGrading(ColorGrading::Builder().toneMapper(&tone).build(*E));
    V->setShadowingEnabled(true); V->setShadowType(View::ShadowType::PCF);
    V->setMultiSampleAntiAliasingOptions({.enabled = true, .sampleCount = 4});
    V->setAntiAliasing(View::AntiAliasing::FXAA); V->setDithering(View::Dithering::NONE);
    R->setClearOptions({.clearColor = {0, 0, 0, 0}, .clear = true});

    Material *carM = loadMat((dir + "/car.filamat").c_str()), *roadM = loadMat((dir + "/road.filamat").c_str()),
             *stripM = loadMat((dir + "/strip.filamat").c_str());
    if (!carM || !roadM || !stripM) return 5;
    auto mi = [&](float3 c, float metal, float rough, float coat, float3 em = {}) {
        auto* m = carM->createInstance(); m->setParameter("baseColor", c); m->setParameter("metallic", metal);
        m->setParameter("roughness", rough); m->setParameter("clearCoat", coat); m->setParameter("emissive", em); return m; };
    std::map<std::string, MaterialInstance*> pal = {
        {"bolt_paint", mi({0.55f, 0.61f, 0.69f}, 0.45f, 0.36f, 1.0f)}, {"bolt_glass", mi({0.012f, 0.016f, 0.022f}, 0, 0.08f, 1.0f)},
        {"bolt_trim", mi({0.015f, 0.016f, 0.018f}, 0, 0.55f, 0)}, {"bolt_lamp", mi({0.8f, 0.85f, 0.9f}, 0, 0.2f, 1.0f, {0.5f, 0.55f, 0.6f})},
        {"bolt_tail", mi({0.55f, 0.01f, 0.01f}, 0, 0.2f, 1.0f, {0.45f, 0.005f, 0.004f})}, {"bolt_rim", mi({0.6f, 0.62f, 0.65f}, 0.9f, 0.3f, 0)},
        {"bolt_tire", mi({0.01f, 0.01f, 0.011f}, 0, 0.8f, 0)}};
    const float3 CS(1.82f, 4.35f, 1.594f);
    auto car = loadObj(argv[5], CS); if (car.empty()) return 6;
    std::vector<std::vector<Entity>> pool(MAX_CARS);
    auto& rm = E->getRenderableManager(); auto& tm = E->getTransformManager();
    for (auto& c : pool) for (auto& [m, mesh] : car) {
        Entity e = place(S, mesh, pal.count(m) ? pal[m] : pal["bolt_trim"], {}, true);
        rm.setLayerMask(rm.getInstance(e), 0xff, 0); c.push_back(e);
    }
    auto* roadI = roadM->createInstance();

    // Dynamic geometry: road (lit, normal up) and the HUD strips (unlit, drawn in the order they were sent).
    auto* up = new std::vector<short4>(MAX_V); auto* idx = new std::vector<uint32_t>(MAX_V);
    { float3 n(0, 0, 1); auto* so = geometry::SurfaceOrientation::Builder().vertexCount(1).normals(&n).build(); short4 q; so->getQuats(&q, 1); delete so;
      for (size_t i = 0; i < MAX_V; i++) { (*up)[i] = q; (*idx)[i] = i; } }
    IndexBuffer* ib = IndexBuffer::Builder().indexCount(MAX_V).bufferType(IndexBuffer::IndexType::UINT).build(*E);
    ib->setBuffer(*E, {idx->data(), MAX_V * 4});
    VertexBuffer* rvb = VertexBuffer::Builder().vertexCount(MAX_V).bufferCount(2)
        .attribute(VertexAttribute::POSITION, 0, VertexBuffer::AttributeType::FLOAT3)
        .attribute(VertexAttribute::TANGENTS, 1, VertexBuffer::AttributeType::SHORT4).normalized(VertexAttribute::TANGENTS).build(*E);
    rvb->setBufferAt(*E, 1, {up->data(), MAX_V * sizeof(short4)});
    VertexBuffer* svb = VertexBuffer::Builder().vertexCount(MAX_V).bufferCount(1)
        .attribute(VertexAttribute::POSITION, 0, VertexBuffer::AttributeType::FLOAT3, 0, 16)
        .attribute(VertexAttribute::COLOR, 0, VertexBuffer::AttributeType::UBYTE4, 12, 16).normalized(VertexAttribute::COLOR).build(*E);
    std::vector<float3> rv; std::vector<CV> sv; rv.reserve(MAX_V); sv.reserve(MAX_V);
    rv.assign(3, float3(0)); sv.assign(3, CV{});
    rvb->setBufferAt(*E, 0, {rv.data(), rv.size() * 12}); svb->setBufferAt(*E, 0, {sv.data(), sv.size() * 16});
    Entity roadE = utils::EntityManager::get().create(), stripE = utils::EntityManager::get().create();
    Box big; big.set(float3(-14, -16, -0.1f), float3(14, 110, 0.1f));
    RenderableManager::Builder(1).boundingBox(big).material(0, roadI).culling(false).castShadows(false).receiveShadows(true)
        .geometry(0, RenderableManager::PrimitiveType::TRIANGLES, rvb, ib, 0, 3).build(*E, roadE);
    RenderableManager::Builder(1).boundingBox(big).material(0, stripM->createInstance()).culling(false).castShadows(false).receiveShadows(false)
        .geometry(0, RenderableManager::PrimitiveType::TRIANGLES, svb, ib, 0, 3).build(*E, stripE);
    S->addEntity(roadE); S->addEntity(stripE);

    Entity sun = utils::EntityManager::get().create();
    LightManager::ShadowOptions so; so.mapSize = 1024; so.shadowFar = 45; so.shadowCascades = 1;
    LightManager::Builder(LightManager::Type::DIRECTIONAL).color({1.0f, 0.96f, 0.9f}).intensity(1.7f)
        .direction(normalize(float3(0.45f, 0.35f, -1.0f))).castShadows(true).shadowOptions(so).build(*E, sun);
    S->addEntity(sun); S->setIndirectLight(makeIbl(0.55f));
    E->flushAndWait();
    Reply ready{0x52454459u, 0}; if (write(out, &ready, sizeof ready) != sizeof ready) return 0;   // "READY"

    std::vector<char> msg;
    for (;;) {
        uint32_t head[2]; if (!readAll(head, 8)) break;
        if (head[0] != 0x46485544u || head[1] < sizeof(Header) || head[1] > MAX_MSG) return 7;
        msg.resize(head[1]); if (!readAll(msg.data(), head[1])) break;
        auto t0 = std::chrono::steady_clock::now();
        const char *p = msg.data(), *end = p + msg.size(); Header h; memcpy(&h, p, sizeof h); p += sizeof h;
        rv.clear(); sv.clear(); bool ok = true;
        for (uint32_t i = 0; i < h.nStrips && ok; i++) {
            StripHead s; if (size_t(end - p) < sizeof s) { ok = false; break; }
            memcpy(&s, p, sizeof s); p += sizeof s;
            if (s.count > MAX_V || size_t(end - p) < s.count * 12ull) { ok = false; break; }
            const float3* v = (const float3*)p; p += s.count * 12ull;
            size_t need = s.count < 3 ? 0 : (s.count - 2) * 3ull;
            if ((s.kind == 0 ? rv.size() : sv.size()) + need > MAX_V) { ok = false; break; }
            float3 off(s.xOff + h.shiftX, 0, s.kind == 0 ? -0.03f : 0.0f);   // road lowered 3 cm: no z-fighting far away
            for (uint32_t k = 0; k + 2 < s.count; k++) {
                float3 t[3] = {v[k] + off, v[k + 1] + off, v[k + 2] + off};
                if (cross(t[1] - t[0], t[2] - t[0]).z < 0) std::swap(t[1], t[2]);   // face up: the road is lit
                for (const float3& q : t) if (s.kind == 0) rv.push_back(q); else sv.push_back({q, s.rgba});
            }
        }
        uint32_t nc = std::min<uint32_t>(h.nCars, MAX_CARS); std::vector<Car> cars(nc);
        if (ok && size_t(end - p) >= h.nCars * sizeof(Car)) { if (nc) memcpy(cars.data(), p, nc * sizeof(Car)); } else ok = false;
        Reply rep{ok ? 0u : 1u, 0};
        if (ok) {
            // The previous frame was flushed and waited for, so these buffers are free to reuse.
            if (!rv.empty()) rvb->setBufferAt(*E, 0, {rv.data(), rv.size() * 12});
            if (!sv.empty()) svb->setBufferAt(*E, 0, {sv.data(), sv.size() * 16});
            auto ri = rm.getInstance(roadE), si = rm.getInstance(stripE);
            rm.setLayerMask(ri, 0xff, rv.empty() ? 0 : 1); rm.setLayerMask(si, 0xff, sv.empty() ? 0 : 1);
            if (!rv.empty()) rm.setGeometryAt(ri, 0, RenderableManager::PrimitiveType::TRIANGLES, rvb, ib, 0, rv.size());
            if (!sv.empty()) rm.setGeometryAt(si, 0, RenderableManager::PrimitiveType::TRIANGLES, svb, ib, 0, sv.size());
            for (size_t i = 0; i < MAX_CARS; i++) for (Entity e : pool[i]) {
                rm.setLayerMask(rm.getInstance(e), 0xff, i < nc ? 1 : 0); if (i >= nc) continue;
                const Car& c = cars[i]; float sx = c.w / CS.x, sy = c.l / CS.y, sz = c.h / CS.z;
                tm.setTransform(tm.getInstance(e), mat4f(float4(c.rx * sx, c.ry * sx, 0, 0), float4(c.fx * sy, c.fy * sy, 0, 0),
                    float4(0, 0, sz, 0), float4(c.x + h.shiftX, c.y, c.z, 1)));
            }
            roadI->setParameter("baseColor", h.dark > 0.5f ? float3(0.015f, 0.016f, 0.018f) : float3(0.10f, 0.104f, 0.112f));
            roadI->setParameter("travel", h.travel);
            const double zn = 0.5, top = zn * std::tan(h.fovy * M_PI / 360.0), right = top * h.aspect;
            cam->setProjection(Camera::Projection::PERSPECTIVE, h.l * right, h.r * right, h.b * top, h.t * top, zn, 220.0);
            cam->lookAt(double3(h.eye[0], h.eye[1], h.eye[2]), double3(h.target[0], h.target[1], h.target[2]), double3(0, 0, 1));
            rep.status = 2;                                              // 2: skipped by frame pacing
            for (int tries = 0; tries < 3 && rep.status == 2; tries++) {
                if (R->beginFrame(sc)) {
                    R->render(V);
                    R->readPixels(0, 0, W, H, backend::PixelBufferDescriptor(shm, size_t(W) * H * 4, backend::PixelDataFormat::RGBA, backend::PixelDataType::UBYTE));
                    R->endFrame(); rep.status = 0;
                }
                E->flushAndWait();
            }
        }
        rep.ms = std::chrono::duration<float, std::milli>(std::chrono::steady_clock::now() - t0).count();
        if (write(out, &rep, sizeof rep) != sizeof rep) break;
    }
    _exit(0);
}
