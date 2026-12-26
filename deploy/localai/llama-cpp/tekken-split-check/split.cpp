// Reads length-prefixed UTF-8 inputs, prints each one's split offsets (one line per input) for the tekken regex.
#include "unicode.h"
#include <cstdio>
#include <fstream>
#include <string>
#include <vector>
int main(int argc, char ** argv) {
    std::ifstream in(argv[1], std::ios::binary);
    std::string rx;
    { std::ifstream r(argv[2]); std::getline(r, rx); }
    std::vector<std::string> exprs = { rx };
    uint32_t n;
    while (in.read(reinterpret_cast<char *>(&n), 4)) {
        std::string s(n, '\0');
        in.read(&s[0], n);
        std::vector<std::string> words;
        try {
            words = unicode_regex_split(s, exprs, false);
        } catch (const std::exception & e) {
            printf("E %s\n", e.what());
            continue;
        }
        for (auto & w : words) printf("%zu ", w.size());
        printf("\n");
    }
}
