#include "io.h"
void Logger::log(const std::string& s) {}
int Parser::parse(const std::string& s) { lg_.log(s); return 0; }
void Config::load() { parser_.parse("x"); log_.log("done"); }
