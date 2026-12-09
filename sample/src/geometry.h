#pragma once
#include <vector>
#include <memory>
namespace geo {
class Vec { public: double x, y; double dot(const Vec& o) const; };
class Shape { public: virtual ~Shape() = default; virtual double area() const = 0; };
class Circle : public Shape {
 public:
  double area() const override;
 private:
  Vec center_;
};
class Polygon : public Shape {
 public:
  double area() const override;
  void add(const Vec& v) { pts_.push_back(v); }
 private:
  std::vector<Vec> pts_;
};
}  // namespace geo
