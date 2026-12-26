/* PS3Native stub: Darwin <math.h> (libm is part of libSystem). */
#pragma once
#ifdef __cplusplus
extern "C" {
#endif
double fabs(double); float fabsf(float);
double sqrt(double); float sqrtf(float);
double sin(double); float sinf(float);
double cos(double); float cosf(float);
double tan(double); float tanf(float);
double asin(double); float asinf(float);
double acos(double); float acosf(float);
double atan(double); float atanf(float);
double atan2(double, double); float atan2f(float, float);
double pow(double, double); float powf(float, float);
double exp(double); float expf(float);
double log(double); float logf(float);
double log10(double); float log10f(float);
double floor(double); float floorf(float);
double ceil(double); float ceilf(float);
double round(double); float roundf(float);
double fmod(double, double); float fmodf(float, float);
double fmin(double, double); float fminf(float, float);
double fmax(double, double); float fmaxf(float, float);
double trunc(double); float truncf(float);
double nearbyint(double); float nearbyintf(float);
double rint(double); float rintf(float);
double fma(double, double, double); float fmaf(float, float, float);
double exp2(double); float exp2f(float);
double log2(double); float log2f(float);
double sinh(double); float sinhf(float);
double cosh(double); float coshf(float);
double tanh(double); float tanhf(float);
double hypot(double, double); float hypotf(float, float);
double copysign(double, double); float copysignf(float, float);
double nextafter(double, double); float nextafterf(float, float);
double remainder(double, double); float remainderf(float, float);
double expm1(double); float expm1f(float);
double log1p(double); float log1pf(float);
double asinh(double); float asinhf(float);
double acosh(double); float acoshf(float);
double atanh(double); float atanhf(float);
double erf(double); float erff(float);
double erfc(double); float erfcf(float);
double tgamma(double); float tgammaf(float);
double lgamma(double); float lgammaf(float);
double cbrt(double); float cbrtf(float);
double scalbn(double, int); float scalbnf(float, int);
double ldexp(double, int); float ldexpf(float, int);
double frexp(double, int *); float frexpf(float, int *);
double modf(double, double *); float modff(float, float *);
int ilogb(double); int ilogbf(float);
double nan(const char *); float nanf(const char *);
long lround(double); long lroundf(float);
long long llround(double); long long llroundf(float);
long lrint(double); long lrintf(float);
long long llrint(double); long long llrintf(float);
double drem(double, double); float dremf(float, float);
double significand(double);
#define signbit(x) __builtin_signbit(x)
#define isnan(x) __builtin_isnan(x)
#define isinf(x) __builtin_isinf(x)
#define isfinite(x) __builtin_isfinite(x)
#define INFINITY __builtin_inf()
#define NAN __builtin_nan("")
#define M_PI 3.14159265358979323846
#define M_E 2.71828182845904523536
#define M_PI_2 1.57079632679489661923
#define M_PI_4 0.78539816339744830962
#define M_SQRT2 1.41421356237309504880
#define HUGE_VAL __builtin_huge_val()
#define HUGE_VALF __builtin_huge_valf()
#define FP_NAN 1
#define FP_INFINITE 2
#define FP_ZERO 3
#define FP_SUBNORMAL 4
#define FP_NORMAL 5
#define fpclassify(x) __builtin_fpclassify(FP_NAN, FP_INFINITE, FP_NORMAL, FP_SUBNORMAL, FP_ZERO, x)
#define isgreater(x, y) __builtin_isgreater(x, y)
#define isless(x, y) __builtin_isless(x, y)
#define islessequal(x, y) __builtin_islessequal(x, y)
#define isgreaterequal(x, y) __builtin_isgreaterequal(x, y)
#define islessgreater(x, y) __builtin_islessgreater(x, y)
#define isunordered(x, y) __builtin_isunordered(x, y)
#ifdef __cplusplus
}
#endif
