#include "render.h"
void Canvas::draw(const geo::Shape& s) { w_ = (int)s.area(); }
void Renderer::run() {
  geo::Circle c; shapes_.push_back(std::make_shared<geo::Circle>(c));
  for (auto& s : shapes_) canvas_->draw(*s);
  auto* p = new geo::Polygon(); canvas_->draw(*p);
}
