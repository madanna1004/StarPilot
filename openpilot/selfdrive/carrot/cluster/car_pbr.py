"""PBR-style car paint for the carrot cluster HUD (raylib, GLSL 100 on the comma / 330 on a PC).

Module kept free of the renderer so it can be tested on a PC with the same OBJ. Vertex colour = albedo,
vertex alpha = material class (see MATERIAL_CLASS). Normals must be smooth (see smooth_normals)."""
import math

MATERIAL_CLASS = {          # alpha byte written into the vertex colour
    "paint": 250, "glass": 200, "trim": 150, "lamp": 110, "tail": 90, "rim": 60, "tire": 30,
}


def material_class_for(name: str) -> int:
    n = name.lower()
    for key in ("glass", "trim", "lamp", "tail", "rim", "tire"):
        if key in n:
            return MATERIAL_CLASS[key]
    if n in ("light",):
        return MATERIAL_CLASS["lamp"]
    if n in ("stop_light", "riting"):
        return MATERIAL_CLASS["tail"]
    if n in ("wheel", "material.003", "material.004", "material.005", "material.006"):
        return MATERIAL_CLASS["tire"]
    if n in ("besi_roda", "material.002"):
        return MATERIAL_CLASS["trim"]
    return MATERIAL_CLASS["paint"]


def smooth_normals(mesh_vertices, crease_deg=55.0):
    """Area-weighted corner normals, split across creases sharper than crease_deg (flat triangle soup in)."""
    tri_count = len(mesh_vertices) // 9
    face_n, keys, acc = [], [], {}
    for t in range(tri_count):
        b = t * 9
        ax, ay, az, bx, by, bz, cx, cy, cz = mesh_vertices[b:b + 9]
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        ln = math.sqrt(nx * nx + ny * ny + nz * nz)
        unit = (nx / ln, ny / ln, nz / ln) if ln > 1e-12 else (0.0, 0.0, 1.0)
        face_n.append(unit)
        for k in range(3):
            o = b + k * 3
            key = (round(mesh_vertices[o] * 2000), round(mesh_vertices[o + 1] * 2000), round(mesh_vertices[o + 2] * 2000))
            keys.append(key)
            acc.setdefault(key, []).append((nx, ny, nz, unit))
    crease = math.cos(math.radians(crease_deg))
    out = []
    for t in range(tri_count):
        fn = face_n[t]
        for k in range(3):
            sx = sy = sz = 0.0
            for nx, ny, nz, u in acc[keys[t * 3 + k]]:
                if u[0] * fn[0] + u[1] * fn[1] + u[2] * fn[2] >= crease:
                    sx += nx; sy += ny; sz += nz
            ln = math.sqrt(sx * sx + sy * sy + sz * sz)
            out.extend((sx / ln, sy / ln, sz / ln) if ln > 1e-12 else fn)
    return out


_VS_BODY = """
ATTR vec3 vertexPosition;
ATTR vec3 vertexNormal;
ATTR vec4 vertexColor;
uniform mat4 mvp;
uniform mat4 matModel;
uniform mat4 matNormal;
VOUT vec3 fragPos;
VOUT vec3 fragNormal;
VOUT vec4 fragColor;
void main() {
    fragPos = vec3(matModel * vec4(vertexPosition, 1.0));
    fragNormal = normalize(vec3(matNormal * vec4(vertexNormal, 0.0)));
    fragColor = vertexColor;
    gl_Position = mvp * vec4(vertexPosition, 1.0);
}
"""

_FS_BODY = """
VIN vec3 fragPos;
VIN vec3 fragNormal;
VIN vec4 fragColor;
uniform vec4 colDiffuse;
uniform vec3 viewPos;
uniform vec3 lightDir;      // towards the light, world space (z up)
uniform float darkTheme;    // 1.0 night look, 0.0 day look

vec3 envColor(vec3 r) {
    // showroom environment in both themes, so the car stays bright and readable on the HUD glass:
    // dark floor, bright horizon band, soft ceiling, long softbox strips along the car
    float up = r.z;
    vec3 floorC = vec3(0.10, 0.11, 0.12);
    vec3 horizonC = mix(vec3(0.95, 0.96, 0.98), vec3(0.82, 0.88, 0.98), darkTheme);
    vec3 ceilC = mix(vec3(0.88, 0.90, 0.93), vec3(0.80, 0.85, 0.95), darkTheme);
    vec3 c = up < 0.0 ? mix(horizonC * 0.6, floorC, clamp(-up * 4.0, 0.0, 1.0))
                      : mix(horizonC, ceilC, smoothstep(0.0, 0.5, up));
    float strip = smoothstep(0.55, 0.85, up) * (1.0 - smoothstep(0.10, 0.28, abs(r.x)));
    float band = smoothstep(0.05, 0.15, up) * (1.0 - smoothstep(0.20, 0.32, up));   // horizon highlight line
    c += strip * 0.45 + band * 0.20;
    return c;
}

void main() {
    vec3 albedo = fragColor.rgb;
    float cls = fragColor.a * 255.0;
    float metal = 0.10, rough = 0.25, refl = 0.38, emit = 0.0, coat = 1.0;
    if (cls < 45.0)       { metal = 0.0; rough = 0.85; refl = 0.04; coat = 0.0; }   // tyre
    else if (cls < 75.0)  { metal = 0.95; rough = 0.25; refl = 0.85; coat = 0.0; }  // machined rim
    else if (cls < 100.0) { metal = 0.0; rough = 0.20; refl = 0.20; emit = 0.55; }  // tail lamp
    else if (cls < 130.0) { metal = 0.0; rough = 0.15; refl = 0.35; emit = 0.70; }  // head lamp
    else if (cls < 175.0) { metal = 0.0; rough = 0.55; refl = 0.08; coat = 0.2; }   // satin trim
    else if (cls < 225.0) { metal = 0.0; rough = 0.04; refl = 0.95; coat = 1.0; }  // glass

    vec3 n = normalize(fragNormal);
    vec3 v = normalize(viewPos - fragPos);
    if (dot(n, v) < 0.0) n = -n;                 // culling is off; light the visible side
    vec3 l = normalize(lightDir);
    vec3 h = normalize(l + v);
    float ndl = max(dot(n, l), 0.0);
    float ndv = max(dot(n, v), 0.0);
    float ndh = max(dot(n, h), 0.0);

    float fres = pow(1.0 - ndv, 5.0);
    vec3 f0 = mix(vec3(0.04), albedo, metal);
    vec3 F = f0 + (1.0 - f0) * fres;

    float wrap = (dot(n, l) + 0.35) / 1.35;      // soft wrap diffuse
    float sky = 0.5 + 0.5 * n.z;
    vec3 ambient = vec3(0.50, 0.52, 0.56) * (0.60 + 0.40 * sky);
    vec3 diffuse = albedo * (1.0 - metal) * (ambient + max(wrap, 0.0) * 0.62);

    float shin = mix(600.0, 8.0, rough);
    float spec = pow(ndh, shin) * (shin + 8.0) / 25.0 * ndl;
    vec3 specC = F * spec * mix(0.9, 1.1, darkTheme);
    float coatSpec = coat * pow(ndh, 900.0) * 3.0 * ndl;          // clear-coat sparkle

    vec3 r = reflect(-v, n);
    vec3 env = envColor(r);
    vec3 envC = env * mix(F, F * albedo + fres * 0.6, metal) * refl * 1.6;
    envC += coat * env * (0.04 + 0.96 * fres) * 0.35;

    float rim = pow(1.0 - ndv, 3.0) * 0.18 * step(175.0, cls);   // edge light separates the silhouette
    vec3 base = mix(diffuse, albedo * 0.35, metal) + specC + envC + coatSpec + rim;
    base += albedo * emit;
    // gentle filmic shoulder so highlights roll off instead of clipping
    base = base / (1.0 + 0.35 * max(max(base.r, base.g), base.b) * step(0.85, max(max(base.r, base.g), base.b)));
    FRAG = vec4(clamp(base, 0.0, 1.0), colDiffuse.a);
}
"""


def shader_sources(glsl_es: bool):
    if glsl_es:
        vs = "#version 100\nprecision mediump float;\n#define ATTR attribute\n#define VOUT varying\n" + _VS_BODY
        fs = ("#version 100\nprecision mediump float;\n#define VIN varying\n#define FRAG gl_FragColor\n" + _FS_BODY)
    else:
        vs = "#version 330\n#define ATTR in\n#define VOUT out\n" + _VS_BODY
        fs = "#version 330\n#define VIN in\nout vec4 finalColor;\n#define FRAG finalColor\n" + _FS_BODY
    return vs, fs


_ROAD_VS = """
ATTR vec3 vertexPosition;
ATTR vec4 vertexColor;
uniform mat4 mvp;
VOUT vec3 fragPos;
VOUT vec4 fragColor;
void main() {
    fragPos = vertexPosition;   // batch vertices are already in world space
    fragColor = vertexColor;
    gl_Position = mvp * vec4(vertexPosition, 1.0);
}
"""

_ROAD_FS = """
VIN vec3 fragPos;
VIN vec4 fragColor;
uniform float travel;     // metres driven, so the grain moves under the car
float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
float vnoise(vec2 p) {
    vec2 i = floor(p), f = fract(p);
    vec2 u = f * f * (3.0 - 2.0 * f);
    return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x), mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x), u.y);
}
void main() {
    vec2 w = vec2(fragPos.x, fragPos.y + travel);
    float grain = hash(floor(w * 14.0)) - 0.5;                    // aggregate speckle
    float wear = vnoise(w * vec2(0.35, 0.08)) - 0.5;               // repaired / worn patches
    float lane = abs(mod(fragPos.x + 1.75, 3.5) - 1.75);               // distance from a lane centre (3.5 m lanes)
    float tracks = 1.0 - 0.06 * (1.0 - smoothstep(0.15, 0.40, abs(lane - 0.8)));   // darker wheel paths
    vec3 c = fragColor.rgb * (1.0 + grain * 0.07 + wear * 0.10) * tracks;
    FRAG = vec4(clamp(c, 0.0, 1.0), fragColor.a);
}
"""


def road_shader_sources(glsl_es: bool):
    if glsl_es:
        head = "#version 100\n#ifdef GL_FRAGMENT_PRECISION_HIGH\nprecision highp float;\n#else\nprecision mediump float;\n#endif\n"
        return (head + "#define ATTR attribute\n#define VOUT varying\n" + _ROAD_VS,
                head + "#define VIN varying\n#define FRAG gl_FragColor\n" + _ROAD_FS)
    return ("#version 330\n#define ATTR in\n#define VOUT out\n" + _ROAD_VS,
            "#version 330\n#define VIN in\nout vec4 finalColor;\n#define FRAG finalColor\n" + _ROAD_FS)
