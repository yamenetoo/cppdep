#pragma once
#include <string>
class Logger { public: void log(const std::string&); };
class Parser { public: int parse(const std::string&); private: Logger lg_; };
class Config { public: void load(); private: Parser parser_; Logger log_; };
