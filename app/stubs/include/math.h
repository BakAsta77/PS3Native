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
#define signbit(x) __builtin_signbit(x)
#define isnan(x) __builtin_isnan(x)
#define isinf(x) __builtin_isinf(x)
#define isfinite(x) __builtin_isfinite(x)
#define INFINITY __builtin_inf()
#define NAN __builtin_nan("")
#define M_PI 3.14159265358979323846
#ifdef __cplusplus
}
#endif
