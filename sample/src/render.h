#pragma once
#include "geometry.h"
#include <memory>
class Canvas { public: void draw(const geo::Shape& s); int w_; };
class Renderer {
 public:
  void run();
 private:
  std::unique_ptr<Canvas> canvas_;
  std::vector<std::shared_ptr<geo::Shape>> shapes_;
};
