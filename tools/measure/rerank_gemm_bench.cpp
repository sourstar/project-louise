// rerank_gemm_bench: the nemotron reranker's matrix products on the card, timed every way we can run them, with
// the bytes of each answer hashed to see which ways reproduce themselves (docs/notes/translator-choice.md,
// "Why the reranker is slower at 8 bits" and "Which would be fastest"; operator 2026-12-12: "Write the
// benchmark and send it to München").
//
// The shapes: llama-nemotron-rerank-1b-v2 = Llama 3.2 1B, 16 layers of 7 products, hidden 2048, FFN 8192,
// 8 KV heads of 64. One document = one forward pass, M = its tokens (pair + template). ggml's layout: a weight
// is [N rows][K], an activation [M][K], the answer [M][N].
//
// Each way, per product:
//   mkl_f16        oneMKL gemm f16 x f16 -> f32: what the engine runs today for the f16 model
//                  (GGML_SYCL_ENABLE_DNN=0, ggml_sycl_op_mul_mat_sycl). Its activations are converted f32 -> f16
//                  first: the PREP cvt_f16 row, added in the SUMMARY.
//   q8_dequant     ggml's dequantize_block<QK8_0> into an f16 scratch (2 values a work-item, as convert.cpp)
//   q8_mkl         q8_dequant + mkl_f16: what the engine runs today for a Q8_0 model at more than 80 columns
//   dnn_f16_llama  oneDNN matmul exactly as llama.cpp's DnnlGemmWrapper::row_gemm calls it (weights as oneDNN's
//                  src, fpmath f16): what GGML_SYCL_ENABLE_DNN=1 would run. det=1 adds set_deterministic(true),
//                  which llama.cpp never sets.
//   dnn_f16        oneDNN matmul, activations as src, weights as oneDNN's weights
//   dnn_w8a16      f16 activations x s8 weights, one f16 scale per 32 along K (Q8_0's own numbers, re-laid:
//                  int8 [N][K] + scales [K/32][N]), fpmath f16 applied to int: oneDNN's weights decompression
//   dnn_w8a16_any  the same, the s8 weights reordered once into oneDNN's preferred layout (a load-time cost)
//   dnn_w8a8_tok   s8 activations (one scale a token; PREP quant_tok) x the same s8 weights: int8 on the XMX
//   dnn_w8a8_g32   s8 activations with one scale per 32 along K, as llama.cpp's q8_1 (PREP quant_g32)
//   dnn_w8a8_pc    s8 x s8 with ONE scale a weight row: the int8 speed ceiling; its numbers are NOT Q8_0's,
//                  so it has no error
// A way oneDNN cannot build is SKIPped with its reason; `impl` names the kernel oneDNN chose (a "ref" one is a
// reference kernel, not a candidate).
//
// Every timed run follows a 256 MiB write (the weights do not stay in the L2 between runs, as in the model) and
// waits for the card. Columns of RESULT: method det M matrix median_ms min_ms TFLOPS rel_err reps_same
// fresh_same hash rows_hash impl.
//   rel_err     max |answer - reference| / max |reference| over 3 rows, the reference in double from the Q8_0
//               values and the f32 activations
//   reps_same   how many of 2 further runs gave the same bytes
//   fresh_same  1 if a primitive built again from nothing gave the same bytes (oneDNN only)
//   hash        the answer's bytes; run the program 3 times (3 fresh loads) and diff the HASH lines
//   rows_hash   the first min(tokens) rows: equal across M means a row's bytes do not depend on the batch
// SUMMARY: 16 x the sum over the 7 products of median + its PREP, per method and M: the products of one
// forward pass, to set against München's per-document times (2026-12-12: f16 67.6 ms at 1,036 tokens,
// 159.2 ms at 2,060).
//
// Build (the engine's image, intel/oneapi 2026.2: icpx, oneMKL, oneDNN):
//   . /opt/intel/oneapi/setvars.sh
//   icpx -fsycl -O2 -std=c++17 tools/measure/rerank_gemm_bench.cpp -o rerank_gemm_bench \
//     -lmkl_sycl_blas -lmkl_intel_ilp64 -lmkl_sequential -lmkl_core -ldnnl
// Run (node paused, one job, measuring.md §6), three times:
//   ./rerank_gemm_bench > run1.tsv 2> run1.err      # defaults: --tokens 76,268,1036,2060,3072 --reps 20
//   grep ^HASH run1.tsv > h1; ... ; diff h1 h2; diff h1 h3
// Options: --tokens a,b,..  --reps N  --warmup N  --device gpu|cpu  --methods m1,m2,..  --scale-down F
//          (divides K and N, for a CPU check)  --selftest (tiny shapes, checks every way that runs, exit 1 on
//          a wrong answer)
// Checked here 2026-12-12 on the CPU SYCL device (dpcpp 2026.1.1, oneMKL 2026.1, oneDNN 3.13.2): --selftest.
#include <sycl/sycl.hpp>
#include <oneapi/mkl.hpp>
#include <oneapi/dnnl/dnnl.hpp>
#include <oneapi/dnnl/dnnl_sycl.hpp>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <functional>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace {

using dt  = dnnl::memory::data_type;
using tag = dnnl::memory::format_tag;

constexpr int QK = 32;

struct block_q8_0 {
    sycl::half d;
    int8_t     qs[QK];
};
static_assert(sizeof(block_q8_0) == 34, "block_q8_0 is ggml's 34 bytes");

struct Matrix {
    const char * name;
    int64_t      K, N;
};

// llama-nemotron-rerank-1b-v2 (Llama 3.2 1B): wq, wk, wv, wo, gate, up, down
const Matrix kMatrices[] = {
    { "attn_q", 2048, 2048 },   { "attn_k", 2048, 512 }, { "attn_v", 2048, 512 }, { "attn_output", 2048, 2048 },
    { "ffn_gate", 2048, 8192 }, { "ffn_up", 2048, 8192 }, { "ffn_down", 8192, 2048 },
};
constexpr int kLayers = 16;

struct Options {
    std::vector<int64_t>  tokens = { 76, 268, 1036, 2060, 3072 };
    int                   reps   = 20;
    int                   warmup = 5;
    std::string           device = "gpu";
    std::set<std::string> methods;  // empty: all
    int64_t               scale_down = 1;
    bool                  selftest   = false;
};

std::vector<int64_t> parse_list(const std::string & s) {
    std::vector<int64_t> v;
    std::stringstream    ss(s);
    std::string          item;
    while (std::getline(ss, item, ',')) {
        if (!item.empty()) {
            v.push_back(std::stoll(item));
        }
    }
    return v;
}

Options parse(int argc, char ** argv) {
    Options o;
    for (int i = 1; i < argc; ++i) {
        const std::string a    = argv[i];
        auto              next = [&]() -> std::string {
            if (i + 1 >= argc) {
                std::fprintf(stderr, "%s needs a value\n", a.c_str());
                std::exit(2);
            }
            return argv[++i];
        };
        if (a == "--tokens") {
            o.tokens = parse_list(next());
        } else if (a == "--reps") {
            o.reps = std::stoi(next());
        } else if (a == "--warmup") {
            o.warmup = std::stoi(next());
        } else if (a == "--device") {
            o.device = next();
        } else if (a == "--methods") {
            std::stringstream ss(next());
            std::string       m;
            while (std::getline(ss, m, ',')) {
                o.methods.insert(m);
            }
        } else if (a == "--scale-down") {
            o.scale_down = std::stoll(next());
        } else if (a == "--selftest") {
            o.selftest = true;
        } else {
            std::fprintf(stderr, "unknown option %s\n", a.c_str());
            std::exit(2);
        }
    }
    if (o.selftest) {
        o.tokens     = { 8, 40 };
        o.reps       = 2;
        o.warmup     = 1;
        o.scale_down = std::max<int64_t>(o.scale_down, 16);
    }
    return o;
}

// splitmix64: the same data on every run and every machine
struct Rng {
    uint64_t s;

    uint64_t next() {
        uint64_t z = (s += 0x9E3779B97F4A7C15ull);
        z          = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
        z          = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
        return z ^ (z >> 31);
    }

    float uniform() { return (float) ((next() >> 11) * (1.0 / 9007199254740992.0)) * 2.0f - 1.0f; }
};

uint64_t hash_bytes(const void * p, size_t n) {
    const auto * b = static_cast<const unsigned char *>(p);
    uint64_t     h = 0xcbf29ce484222325ull;
    size_t       i = 0;
    for (; i + 8 <= n; i += 8) {
        uint64_t w;
        std::memcpy(&w, b + i, 8);
        h ^= w;
        h *= 0x100000001b3ull;
        h ^= h >> 29;
    }
    for (; i < n; ++i) {
        h ^= b[i];
        h *= 0x100000001b3ull;
    }
    return h;
}

double median(std::vector<double> v) {
    std::sort(v.begin(), v.end());
    const size_t n = v.size();
    return n == 0 ? NAN : (n % 2 ? v[n / 2] : 0.5 * (v[n / 2 - 1] + v[n / 2]));
}

template <typename T> T * dev_alloc(sycl::queue & q, size_t n) {
    T * p = sycl::malloc_device<T>(n, q);
    if (!p) {
        throw std::runtime_error("device allocation of " + std::to_string(n * sizeof(T)) + " bytes failed");
    }
    return p;
}

template <typename T> T * dev_copy(sycl::queue & q, const std::vector<T> & h) {
    T * p = dev_alloc<T>(q, h.size());
    q.memcpy(p, h.data(), h.size() * sizeof(T)).wait();
    return p;
}

// ---- the engine's own kernels, as the engine runs them ----

// convert.cpp dequantize_block<QK8_0, QR8_0, dequantize_q8_0> with GGML_SYCL_F16 (dfloat2 = half2): two values a
// work-item, the product in half, work-groups of SYCL_DEQUANTIZE_BLOCK_SIZE = 256
void dequant_q8_0_f16(sycl::queue & q, const block_q8_0 * x, sycl::half * y, int64_t k) {
    constexpr int64_t BS = 256;
    const int64_t     nb = (k + 2 * BS - 1) / (2 * BS);
    q.parallel_for(sycl::nd_range<1>(nb * BS, BS), [=](sycl::nd_item<1> it) {
        const int64_t i = 2 * (int64_t) it.get_global_id(0);
        if (i >= k) {
            return;
        }
        const int64_t    ib  = i / QK;
        const int        iqs = (int) (i % QK);
        const sycl::half d   = x[ib].d;
        sycl::half       v0  = (sycl::half) x[ib].qs[iqs + 0];
        sycl::half       v1  = (sycl::half) x[ib].qs[iqs + 1];
        v0 *= d;
        v1 *= d;
        y[i + 0] = v0;
        y[i + 1] = v1;
    });
}

// the f32 -> f16 conversion of src1 before the library GEMM (one value a work-item)
void cvt_f32_f16(sycl::queue & q, const float * x, sycl::half * y, int64_t n) {
    q.parallel_for(sycl::range<1>(n), [=](sycl::id<1> i) { y[i] = (sycl::half) x[i]; });
}

// activations to s8, one scale a token (row of K): a work-group a row
void quant_tok(sycl::queue & q, const float * x, int8_t * y, float * scale, int64_t M, int64_t K) {
    constexpr int WG = 256;
    q.parallel_for(sycl::nd_range<1>(M * WG, WG), [=](sycl::nd_item<1> it) {
        const int64_t r    = it.get_group(0);
        const int     t    = it.get_local_id(0);
        float         amax = 0.0f;
        for (int64_t k = t; k < K; k += WG) {
            amax = sycl::fmax(amax, sycl::fabs(x[r * K + k]));
        }
        amax          = sycl::reduce_over_group(it.get_group(), amax, sycl::maximum<float>());
        const float d = amax / 127.0f;
        const float id = d > 0.0f ? 1.0f / d : 0.0f;
        for (int64_t k = t; k < K; k += WG) {
            y[r * K + k] = (int8_t) sycl::clamp(sycl::round(x[r * K + k] * id), -127.0f, 127.0f);
        }
        if (t == 0) {
            scale[r] = d;
        }
    });
}

// activations to s8, one scale per 32 along K (llama.cpp's q8_1 grouping): a work-item a group
void quant_g32(sycl::queue & q, const float * x, int8_t * y, float * scale, int64_t M, int64_t K) {
    const int64_t G = K / QK;
    q.parallel_for(sycl::range<1>(M * G), [=](sycl::id<1> id) {
        const int64_t r    = id[0] / G;
        const int64_t g    = id[0] % G;
        const float * xs   = x + r * K + g * QK;
        float         amax = 0.0f;
        for (int j = 0; j < QK; ++j) {
            amax = sycl::fmax(amax, sycl::fabs(xs[j]));
        }
        const float d  = amax / 127.0f;
        const float di = d > 0.0f ? 1.0f / d : 0.0f;
        for (int j = 0; j < QK; ++j) {
            y[r * K + g * QK + j] = (int8_t) sycl::clamp(sycl::round(xs[j] * di), -127.0f, 127.0f);
        }
        scale[r * G + g] = d;
    });
}

// ---- data ----

struct HostWeights {
    std::vector<block_q8_0> q8;      // [N][K/32]
    std::vector<float>      deq;     // [N][K], float(d) * q: the reference's weights
    std::vector<sycl::half> f16;     // [N][K], half(q) * half(d), as the engine's dequantize writes them
    std::vector<int8_t>     s8;      // [N][K]
    std::vector<sycl::half> sc;      // [K/32][N]
    std::vector<sycl::half> sc_row;  // [N], the largest d of the row (the ceiling's numbers are not Q8_0's)
};

HostWeights make_weights(int64_t K, int64_t N, uint64_t seed) {
    HostWeights w;
    Rng         rng{ seed };
    const int64_t nb = K / QK;
    w.q8.resize(N * nb);
    w.deq.resize(N * K);
    w.f16.resize(N * K);
    w.s8.resize(N * K);
    w.sc.resize(nb * N);
    w.sc_row.resize(N);
    std::vector<float> row(K);
    for (int64_t n = 0; n < N; ++n) {
        for (int64_t k = 0; k < K; ++k) {
            row[k] = 0.04f * rng.uniform();
        }
        float dmax = 0.0f;
        for (int64_t b = 0; b < nb; ++b) {
            // ggml's quantize_row_q8_0_ref
            float amax = 0.0f;
            for (int j = 0; j < QK; ++j) {
                amax = std::max(amax, std::fabs(row[b * QK + j]));
            }
            const float d  = amax / 127.0f;
            const float id = d ? 1.0f / d : 0.0f;
            block_q8_0 & blk = w.q8[n * nb + b];
            blk.d            = (sycl::half) d;
            for (int j = 0; j < QK; ++j) {
                blk.qs[j] = (int8_t) std::lround(row[b * QK + j] * id);
            }
            const float dh = (float) blk.d;
            dmax           = std::max(dmax, dh);
            for (int j = 0; j < QK; ++j) {
                const int64_t k = b * QK + j;
                w.deq[n * K + k] = dh * (float) blk.qs[j];
                sycl::half v     = (sycl::half) blk.qs[j];
                v *= blk.d;
                w.f16[n * K + k] = v;
                w.s8[n * K + k]  = blk.qs[j];
            }
            w.sc[b * N + n] = blk.d;
        }
        w.sc_row[n] = (sycl::half) dmax;
    }
    return w;
}

// activations [Mmax][K]: uniform, with a few outlier channels as LLM activations have (they are what int8
// activations lose)
std::vector<float> make_activations(int64_t M, int64_t K, uint64_t seed) {
    std::vector<float> x(M * K);
    Rng                rng{ seed };
    for (int64_t m = 0; m < M; ++m) {
        for (int64_t k = 0; k < K; ++k) {
            const float o = (k % 509 == 7) ? 12.0f : 1.0f;
            x[m * K + k]  = o * rng.uniform();
        }
    }
    return x;
}

struct DevMatrix {
    Matrix       mat;
    HostWeights  host;
    block_q8_0 * q8     = nullptr;
    sycl::half * f16    = nullptr;
    int8_t *     s8     = nullptr;
    sycl::half * sc     = nullptr;
    sycl::half * sc_row = nullptr;
};

struct DevActivations {
    int64_t            K = 0;
    std::vector<float> host;
    float *            f32 = nullptr;
    sycl::half *       f16 = nullptr;
    int8_t *           s8_tok = nullptr;
    float *            sc_tok = nullptr;
    int8_t *           s8_g32 = nullptr;
    float *            sc_g32 = nullptr;
};

// ---- oneDNN ----

enum class DnnKind { f16_llama, f16, w8a16, w8a16_any, w8a8_tok, w8a8_g32, w8a8_pc };

struct DnnOp {
    dnnl::matmul                         prim;
    std::unordered_map<int, dnnl::memory> args;
    std::string                          impl;
    std::shared_ptr<void>                owned;  // a reordered weight copy
};

DnnOp make_dnn(DnnKind kind, bool det, dnnl::engine & eng, dnnl::stream & strm, sycl::queue & q, int64_t M,
               const DevMatrix & w, const DevActivations & x, float * y) {
    const int64_t        K = w.mat.K, N = w.mat.N;
    dnnl::primitive_attr attr;
    if (det) {
        attr.set_deterministic(true);
    }
    DnnOp op;
    if (kind == DnnKind::f16_llama) {
        // DnnlGemmWrapper::row_gemm(m = N, n = M, k = K, a = weights, b = activations); its C (dims {N, M},
        // strides {1, N}) is [M][N] in memory, like every other way
        attr.set_fpmath_mode(dnnl::fpmath_mode::f16);
        const dnnl::memory::desc a_md({ 1, 1, N, K }, dt::f16, { N * K, N * K, K, 1 });
        const dnnl::memory::desc b_md({ 1, 1, K, M }, dt::f16, { K * M, K * M, 1, K });
        const dnnl::memory::desc c_md({ 1, 1, N, M }, dt::f32, { N * M, N * M, 1, N });
        const dnnl::matmul::primitive_desc pd(eng, a_md, b_md, c_md, attr);
        op.prim = dnnl::matmul(pd);
        op.impl = pd.impl_info_str();
        op.args = { { DNNL_ARG_SRC, dnnl::memory(a_md, eng, (void *) w.f16) },
                    { DNNL_ARG_WEIGHTS, dnnl::memory(b_md, eng, (void *) x.f16) },
                    { DNNL_ARG_DST, dnnl::memory(c_md, eng, (void *) y) } };
        return op;
    }
    const bool int8_src = kind == DnnKind::w8a8_tok || kind == DnnKind::w8a8_g32 || kind == DnnKind::w8a8_pc;
    const bool s8_wei   = kind != DnnKind::f16;
    const dnnl::memory::desc src_md({ M, K }, int8_src ? dt::s8 : dt::f16, { K, 1 });
    const dnnl::memory::desc wei_md({ K, N }, s8_wei ? dt::s8 : dt::f16, { 1, K });  // ggml's [N][K]
    const dnnl::memory::desc dst_md({ M, N }, dt::f32, { N, 1 });
    const void *             src_ptr = int8_src ? (kind == DnnKind::w8a8_g32 ? (void *) x.s8_g32 : (void *) x.s8_tok)
                                                : (void *) x.f16;
    if (kind == DnnKind::w8a16 || kind == DnnKind::w8a16_any) {
        attr.set_scales(DNNL_ARG_WEIGHTS, (1 << 0) | (1 << 1), { QK, 1 }, dt::f16);
        attr.set_fpmath_mode(dnnl::fpmath_mode::f16, true);
    } else if (kind == DnnKind::w8a8_tok || kind == DnnKind::w8a8_g32) {
        attr.set_scales(DNNL_ARG_SRC, (1 << 0) | (1 << 1), { 1, kind == DnnKind::w8a8_tok ? K : QK }, dt::f32);
        attr.set_scales(DNNL_ARG_WEIGHTS, (1 << 0) | (1 << 1), { QK, 1 }, dt::f16);
    } else if (kind == DnnKind::w8a8_pc) {
        attr.set_scales(DNNL_ARG_SRC, (1 << 0) | (1 << 1), { 1, K }, dt::f32);
        attr.set_scales(DNNL_ARG_WEIGHTS, 1 << 1, {}, dt::f16);
    } else {
        attr.set_fpmath_mode(dnnl::fpmath_mode::f16);
    }
    const dnnl::memory::desc wei_any({ K, N }, dt::s8, tag::any);
    const dnnl::matmul::primitive_desc pd(eng, src_md, kind == DnnKind::w8a16_any ? wei_any : wei_md, dst_md, attr);
    op.prim = dnnl::matmul(pd);
    op.impl = pd.impl_info_str();

    const void * wei_ptr = s8_wei ? (void *) w.s8 : (void *) w.f16;
    dnnl::memory wei_mem(wei_md, eng, (void *) wei_ptr);
    if (kind == DnnKind::w8a16_any && pd.weights_desc() != wei_md) {
        void * buf = sycl::malloc_device(pd.weights_desc().get_size(), q);
        if (!buf) {
            throw std::runtime_error("no room for the reordered weights");
        }
        op.owned = std::shared_ptr<void>(buf, [&q](void * p) { sycl::free(p, q); });
        dnnl::memory to(pd.weights_desc(), eng, buf);
        dnnl::reorder(wei_mem, to).execute(strm, wei_mem, to);
        strm.wait();
        wei_mem = to;
        op.impl += " (weights reordered)";
    }
    op.args = { { DNNL_ARG_SRC, dnnl::memory(src_md, eng, (void *) src_ptr) },
                { DNNL_ARG_WEIGHTS, wei_mem },
                { DNNL_ARG_DST, dnnl::memory(dst_md, eng, (void *) y) } };
    if (kind == DnnKind::w8a16 || kind == DnnKind::w8a16_any || kind == DnnKind::w8a8_tok ||
        kind == DnnKind::w8a8_g32) {
        const dnnl::memory::desc sc_md({ K / QK, N }, dt::f16, { N, 1 });
        op.args.insert({ DNNL_ARG_ATTR_SCALES | DNNL_ARG_WEIGHTS, dnnl::memory(sc_md, eng, (void *) w.sc) });
    }
    if (kind == DnnKind::w8a8_pc) {
        const dnnl::memory::desc sc_md({ N }, dt::f16, { 1 });
        op.args.insert({ DNNL_ARG_ATTR_SCALES | DNNL_ARG_WEIGHTS, dnnl::memory(sc_md, eng, (void *) w.sc_row) });
    }
    if (kind == DnnKind::w8a8_tok || kind == DnnKind::w8a8_pc) {
        const dnnl::memory::desc sc_md({ M, 1 }, dt::f32, { 1, 1 });
        op.args.insert({ DNNL_ARG_ATTR_SCALES | DNNL_ARG_SRC, dnnl::memory(sc_md, eng, (void *) x.sc_tok) });
    }
    if (kind == DnnKind::w8a8_g32) {
        const dnnl::memory::desc sc_md({ M, K / QK }, dt::f32, { K / QK, 1 });
        op.args.insert({ DNNL_ARG_ATTR_SCALES | DNNL_ARG_SRC, dnnl::memory(sc_md, eng, (void *) x.sc_g32) });
    }
    return op;
}

// ---- running ----

struct Way {
    std::string           method;
    int                   det;         // -1: not oneDNN
    bool                  q8_numbers;  // compared with the reference
    std::function<void()> run;
    std::function<void()> rebuild;     // a fresh primitive; empty for the library GEMM
    std::string           impl;
};

struct Bench {
    Options       opt;
    sycl::queue   q;
    dnnl::engine  eng;
    dnnl::stream  strm;
    char *        flush_buf  = nullptr;
    size_t        flush_size = 256u << 20;
    int           failures   = 0;
    // SUMMARY: (method, det, M) -> sum of medians over the products, and how many products ran
    std::map<std::tuple<std::string, int, int64_t>, std::pair<double, int>> sums;
    std::map<std::pair<int64_t, int64_t>, double>                            prep_cvt, prep_tok, prep_g32;

    bool wanted(const std::string & m) const { return opt.methods.empty() || opt.methods.count(m) > 0; }

    void flush() { q.fill(flush_buf, (char) 1, flush_size).wait(); }

    std::vector<double> time(const std::function<void()> & f, int warm, int reps) {
        for (int i = 0; i < warm; ++i) {
            f();
            q.wait();
        }
        std::vector<double> t;
        for (int i = 0; i < reps; ++i) {
            flush();
            const auto t0 = std::chrono::steady_clock::now();
            f();
            q.wait();
            strm.wait();
            const auto t1 = std::chrono::steady_clock::now();
            t.push_back(std::chrono::duration<double, std::milli>(t1 - t0).count());
        }
        return t;
    }

    uint64_t answer_hash(const float * y, int64_t n, std::vector<float> & host) {
        host.resize(n);
        q.memcpy(host.data(), y, n * sizeof(float)).wait();
        return hash_bytes(host.data(), n * sizeof(float));
    }
};

double reference(const DevActivations & x, const DevMatrix & w, int64_t r, int64_t n) {
    const int64_t K = w.mat.K;
    double        s = 0.0;
    for (int64_t k = 0; k < K; ++k) {
        s += (double) x.host[r * K + k] * (double) w.host.deq[n * K + k];
    }
    return s;
}

void run_way(Bench & b, Way & way, int64_t M, const DevMatrix & w, const DevActivations & x, float * y,
             int64_t rows0) {
    const int64_t K = w.mat.K, N = w.mat.N;
    char          head[160];
    std::snprintf(head, sizeof head, "%s\t%d\t%lld\t%s", way.method.c_str(), way.det, (long long) M, w.mat.name);
    try {
        const std::vector<double> t   = b.time(way.run, b.opt.warmup, b.opt.reps);
        const double              med = median(t);
        const double              mn  = *std::min_element(t.begin(), t.end());
        std::vector<float>        host;
        const uint64_t            h0 = b.answer_hash(y, M * N, host);

        double err = NAN;
        if (way.q8_numbers) {
            double num = 0.0, den = 0.0;
            bool   finite = true;
            for (int64_t r : { (int64_t) 0, M / 2, M - 1 }) {
                for (int64_t n = 0; n < N; ++n) {
                    const double ref = reference(x, w, r, n);
                    const double got = host[r * N + n];
                    finite           = finite && std::isfinite(got);
                    num              = std::max(num, std::fabs(got - ref));
                    den              = std::max(den, std::fabs(ref));
                }
            }
            err = finite ? num / std::max(den, 1e-30) : INFINITY;
            const double bound = way.method.find("w8a8") != std::string::npos ? 5e-2 : 1e-2;
            if (b.opt.selftest && !(err <= bound)) {
                std::fprintf(stderr, "SELFTEST FAIL %s: rel_err %g above %g\n", head, err, bound);
                ++b.failures;
            }
        }
        // the first rows0 rows (every way writes [M][N], llama.cpp's oneDNN call included)
        const uint64_t hrows = hash_bytes(host.data(), rows0 * N * sizeof(float));
        int same = 0;
        for (int i = 0; i < 2; ++i) {
            way.run();
            b.q.wait();
            b.strm.wait();
            std::vector<float> h2;
            same += b.answer_hash(y, M * N, h2) == h0;
        }
        std::string fresh = "-";
        if (way.rebuild) {
            way.rebuild();
            way.run();
            b.q.wait();
            b.strm.wait();
            std::vector<float> h3;
            fresh = b.answer_hash(y, M * N, h3) == h0 ? "1" : "0";
        }
        const double tflops = 2.0 * (double) M * N * K / (med * 1e-3) / 1e12;
        std::printf("RESULT\t%s\t%.4f\t%.4f\t%.2f\t%s\t%d/2\t%s\t%016llx\t%016llx\t%s\n", head, med, mn, tflops,
                    std::isnan(err) ? "-" : (std::to_string(err)).c_str(), same, fresh.c_str(),
                    (unsigned long long) h0, (unsigned long long) hrows, way.impl.c_str());
        std::printf("HASH\t%s\t%016llx\n", head, (unsigned long long) h0);
        std::fflush(stdout);
        auto & s = b.sums[{ way.method, way.det, M }];
        s.first += med;
        s.second += 1;
    } catch (const std::exception & e) {
        std::printf("SKIP\t%s\t%s\n", head, e.what());
        std::fflush(stdout);
    }
}

void prep_row(Bench & b, const char * kind, int64_t M, int64_t K, const std::function<void()> & f,
              std::map<std::pair<int64_t, int64_t>, double> & into) {
    if (into.count({ M, K })) {
        return;
    }
    const double med = median(b.time(f, b.opt.warmup, b.opt.reps));
    into[{ M, K }]   = med;
    std::printf("PREP\t%s\t%lld\t%lld\t%.4f\n", kind, (long long) M, (long long) K, med);
    std::fflush(stdout);
}

}  // namespace

int main(int argc, char ** argv) try {
    Bench b;
    b.opt = parse(argc, argv);
    if (b.opt.device == "cpu") {
        b.q = sycl::queue(sycl::cpu_selector_v, sycl::property::queue::in_order{});
    } else {
        b.q = sycl::queue(sycl::gpu_selector_v, sycl::property::queue::in_order{});
    }
    b.eng  = dnnl::sycl_interop::make_engine(b.q.get_device(), b.q.get_context());
    b.strm = dnnl::sycl_interop::make_stream(b.eng, b.q);
    const auto * v = dnnl::version();
    std::printf("DEVICE\t%s\tdriver %s\toneDNN %d.%d.%d (%s)\n",
                b.q.get_device().get_info<sycl::info::device::name>().c_str(),
                b.q.get_device().get_info<sycl::info::device::driver_version>().c_str(), v->major, v->minor,
                v->patch, v->hash);
    if (b.opt.selftest) {
        b.flush_size = 1u << 20;
    }
    b.flush_buf = dev_alloc<char>(b.q, b.flush_size);

    const int64_t sd   = b.opt.scale_down;
    const int64_t Mmax = *std::max_element(b.opt.tokens.begin(), b.opt.tokens.end());
    const int64_t R0   = *std::min_element(b.opt.tokens.begin(), b.opt.tokens.end());

    // activations per K, shared by the products of that K
    std::map<int64_t, DevActivations> acts;
    std::vector<DevMatrix>            mats;
    uint64_t                          seed = 1;
    for (const Matrix & m0 : kMatrices) {
        Matrix m{ m0.name, m0.K / sd, m0.N / sd };
        if (m.K % QK || m.K <= 0 || m.N <= 0) {
            std::fprintf(stderr, "--scale-down %lld leaves %s with K=%lld\n", (long long) sd, m.name, (long long) m.K);
            return 2;
        }
        DevMatrix d;
        d.mat    = m;
        d.host   = make_weights(m.K, m.N, 1000 + seed++);
        d.q8     = dev_copy(b.q, d.host.q8);
        d.f16    = dev_copy(b.q, d.host.f16);
        d.s8     = dev_copy(b.q, d.host.s8);
        d.sc     = dev_copy(b.q, d.host.sc);
        d.sc_row = dev_copy(b.q, d.host.sc_row);
        mats.push_back(std::move(d));
        if (!acts.count(m.K)) {
            DevActivations a;
            a.K      = m.K;
            a.host   = make_activations(Mmax, m.K, 7 + (uint64_t) m.K);
            a.f32    = dev_copy(b.q, a.host);
            a.f16    = dev_alloc<sycl::half>(b.q, Mmax * m.K);
            a.s8_tok = dev_alloc<int8_t>(b.q, Mmax * m.K);
            a.sc_tok = dev_alloc<float>(b.q, Mmax);
            a.s8_g32 = dev_alloc<int8_t>(b.q, Mmax * m.K);
            a.sc_g32 = dev_alloc<float>(b.q, Mmax * (m.K / QK));
            acts.emplace(m.K, std::move(a));
        }
    }
    int64_t max_mn = 0, max_nk = 0;
    for (const DevMatrix & d : mats) {
        max_mn = std::max(max_mn, Mmax * d.mat.N);
        max_nk = std::max(max_nk, d.mat.N * d.mat.K);
    }
    float *      y       = dev_alloc<float>(b.q, max_mn);
    sycl::half * scratch = dev_alloc<sycl::half>(b.q, max_nk);

    for (const int64_t M : b.opt.tokens) {
        for (const DevMatrix & w : mats) {
            const int64_t    K = w.mat.K, N = w.mat.N;
            DevActivations & x = acts.at(K);
            // the activations every way reads, made once for this M (PREP times them)
            prep_row(b, "cvt_f16", M, K, [&] { cvt_f32_f16(b.q, x.f32, x.f16, M * K); }, b.prep_cvt);
            prep_row(b, "quant_tok", M, K, [&] { quant_tok(b.q, x.f32, x.s8_tok, x.sc_tok, M, K); }, b.prep_tok);
            prep_row(b, "quant_g32", M, K, [&] { quant_g32(b.q, x.f32, x.s8_g32, x.sc_g32, M, K); }, b.prep_g32);
            cvt_f32_f16(b.q, x.f32, x.f16, M * K);
            quant_tok(b.q, x.f32, x.s8_tok, x.sc_tok, M, K);
            quant_g32(b.q, x.f32, x.s8_g32, x.sc_g32, M, K);
            b.q.wait();

            std::vector<Way> ways;
            auto mkl = [&b, &w, &x, y, M, K, N](const sycl::half * a) {
                oneapi::mkl::blas::column_major::gemm(b.q, oneapi::mkl::transpose::trans,
                                                      oneapi::mkl::transpose::nontrans, N, M, K, 1.0f, a, K, x.f16,
                                                      K, 0.0f, y, N);
            };
            if (b.wanted("mkl_f16")) {
                ways.push_back({ "mkl_f16", -1, true, [=] { mkl(w.f16); }, {}, "oneMKL gemm f16 f16 f32" });
            }
            if (b.wanted("q8_dequant")) {
                // its answer is the scratch, not y: time it, take no hash of y
                const double med = median(b.time([&] { dequant_q8_0_f16(b.q, w.q8, scratch, N * K); },
                                                 b.opt.warmup, b.opt.reps));
                std::printf("RESULT\tq8_dequant\t-1\t%lld\t%s\t%.4f\t-\t-\t-\t-\t-\t-\t-\tggml dequantize_block<QK8_0>\n",
                            (long long) M, w.mat.name, med);
                auto & s = b.sums[{ "q8_dequant", -1, M }];
                s.first += med;
                s.second += 1;
            }
            if (b.wanted("q8_mkl")) {
                ways.push_back({ "q8_mkl", -1, true,
                                 [=, &b] {
                                     dequant_q8_0_f16(b.q, w.q8, scratch, N * K);
                                     mkl(scratch);
                                 },
                                 {}, "ggml dequantize_block<QK8_0> + oneMKL gemm f16" });
            }
            const struct {
                const char * name;
                DnnKind      kind;
                bool         q8;
                bool         dets[2];
            } dnn_ways[] = {
                { "dnn_f16_llama", DnnKind::f16_llama, true, { true, true } },
                { "dnn_f16", DnnKind::f16, true, { true, true } },
                { "dnn_w8a16", DnnKind::w8a16, true, { true, true } },
                { "dnn_w8a16_any", DnnKind::w8a16_any, true, { false, true } },
                { "dnn_w8a8_tok", DnnKind::w8a8_tok, true, { true, true } },
                { "dnn_w8a8_g32", DnnKind::w8a8_g32, true, { true, true } },
                { "dnn_w8a8_pc", DnnKind::w8a8_pc, false, { false, true } },
            };
            std::vector<std::shared_ptr<DnnOp>> keep;
            for (const auto & dw : dnn_ways) {
                if (!b.wanted(dw.name)) {
                    continue;
                }
                for (int det = 0; det < 2; ++det) {
                    if (!dw.dets[det]) {
                        continue;
                    }
                    auto op = std::make_shared<DnnOp>();
                    try {
                        *op = make_dnn(dw.kind, det, b.eng, b.strm, b.q, M, w, x, y);
                    } catch (const std::exception & e) {
                        std::printf("SKIP\t%s\t%d\t%lld\t%s\t%s\n", dw.name, det, (long long) M, w.mat.name, e.what());
                        continue;
                    }
                    keep.push_back(op);
                    const DnnKind kind = dw.kind;
                    ways.push_back({ dw.name, det, dw.q8,
                                     [op, &b] { op->prim.execute(b.strm, op->args); },
                                     [op, kind, det, &b, M, &w, &x, y] {
                                         *op = make_dnn(kind, det, b.eng, b.strm, b.q, M, w, x, y);
                                     },
                                     op->impl });
                }
            }
            for (Way & way : ways) {
                run_way(b, way, M, w, x, y, R0);
            }
        }
    }

    // one forward pass: 16 x the products, each with the preparation of its activations
    const int64_t n_mats = (int64_t) mats.size();
    for (const auto & [key, s] : b.sums) {
        const auto & [method, det, M] = key;
        if (s.second != n_mats) {
            std::printf("SUMMARY\t%s\t%d\t%lld\tincomplete (%d of %lld products)\n", method.c_str(), det,
                        (long long) M, s.second, (long long) n_mats);
            continue;
        }
        double prep = 0.0;
        for (const DevMatrix & w : mats) {
            const std::pair<int64_t, int64_t> mk{ M, w.mat.K };
            if (method == "dnn_w8a8_tok" || method == "dnn_w8a8_pc") {
                prep += b.prep_tok[mk];
            } else if (method == "dnn_w8a8_g32") {
                prep += b.prep_g32[mk];
            } else if (method != "q8_dequant") {
                prep += b.prep_cvt[mk];
            }
        }
        std::printf("SUMMARY\t%s\t%d\t%lld\tforward %.2f ms (products %.2f + activations %.2f)\n", method.c_str(),
                    det, (long long) M, kLayers * (s.first + prep), kLayers * s.first, kLayers * prep);
    }
    if (b.opt.selftest) {
        std::printf("SELFTEST %s (%d wrong)\n", b.failures ? "FAIL" : "PASS", b.failures);
        return b.failures ? 1 : 0;
    }
    return 0;
} catch (const std::exception & e) {
    std::fprintf(stderr, "error: %s\n", e.what());
    return 1;
}
