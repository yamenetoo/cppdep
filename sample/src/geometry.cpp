#include "geometry.h"
namespace geo {
double Vec::dot(const Vec& o) const { return x*o.x + y*o.y; }
double Circle::area() const { Vec v = center_; return 3.14 * v.dot(v); }
double Polygon::area() const { double s = 0; for (auto& p : pts_) { Vec q = p; s += q.dot(p); } return s; }
}
