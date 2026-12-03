// Recover Wwise event names for a default skin by meet-in-the-middle over a token list.
// A name only counts if the same name with the target skin id is an event in the target banks,
// which filters 32-bit FNV false positives and keeps only events that can be remapped.
//
// usage: wwise_crack <words.txt> <target_event_ids.txt> <default_event_ids.txt> <default_id> <target_id>
// output: "<default_event_id> <name>" per line
#include <ctype.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define P 16777619u
#define MAXTOK 1400
static char tok[MAXTOK][48];
static int ntok;
static uint32_t twins[8192];
static int ntwins;

static uint32_t fnv_from(uint32_t h, const char *s) {
    for (; *s; s++) { h *= P; h ^= (uint8_t)tolower((unsigned char)*s); }
    return h;
}
static uint32_t pinv;
static uint32_t unfnv(uint32_t h, const char *t) {
    for (int i = (int)strlen(t) - 1; i >= 0; i--) { h ^= (uint8_t)tolower((unsigned char)t[i]); h *= pinv; }
    return h;
}
typedef struct { uint32_t st, idx; } E;
static int cmpE(const void *a, const void *b) {
    uint32_t x = ((const E *)a)->st, y = ((const E *)b)->st;
    return x < y ? -1 : x > y;
}
static int cmpU(const void *a, const void *b) {
    uint32_t x = *(const uint32_t *)a, y = *(const uint32_t *)b;
    return x < y ? -1 : x > y;
}
static int is_twin(uint32_t h) { return bsearch(&h, twins, ntwins, 4, cmpU) != NULL; }

static void head_of(uint32_t id, char *out) {
    int T = ntok;
    out[0] = 0;
    if (id == 0xffffffffu) return;
    if (id < (uint32_t)T) { strcat(out, tok[id]); return; }
    id -= T;
    if (id < (uint32_t)(T * T)) { strcat(out, tok[id / T]); strcat(out, tok[id % T]); return; }
    id -= T * T;
    strcat(out, tok[id / (T * T)]); strcat(out, tok[(id / T) % T]); strcat(out, tok[id % T]);
}

int main(int argc, char **argv) {
    if (argc != 6) { fprintf(stderr, "usage: %s words twins targets default_id target_id\n", argv[0]); return 2; }
    uint32_t x = P;
    for (int i = 0; i < 5; i++) x *= 2 - P * x;
    pinv = x;

    char w[64];
    FILE *f = fopen(argv[1], "r");
    while (fscanf(f, "%63s", w) == 1 && ntok < MAXTOK - 40) {
        strcpy(tok[ntok++], w);
        snprintf(tok[ntok++], 48, "_%s", w);
    }
    fclose(f);
    for (int n = 1; n <= 9; n++) {
        snprintf(tok[ntok++], 48, "%d", n);
        snprintf(tok[ntok++], 48, "0%d", n);
        snprintf(tok[ntok++], 48, "_%d", n);
        snprintf(tok[ntok++], 48, "_0%d", n);
    }
    f = fopen(argv[2], "r");
    while (ntwins < 8192 && fscanf(f, "%u", &twins[ntwins]) == 1) ntwins++;
    fclose(f);
    qsort(twins, ntwins, 4, cmpU);
    uint32_t tg[2048];
    int nt = 0;
    f = fopen(argv[3], "r");
    while (nt < 2048 && fscanf(f, "%u", &tg[nt]) == 1) nt++;
    fclose(f);
    const char *dst = argv[4], *src = argv[5];

    const char *tmpl[] = {"play_%s_", "stop_%s_", "play_vo_%s_", "stop_vo_%s_", "play_show_%s_",
                          "play_show_vo_%s_", "stop_show_%s_", "play_%s", "play_vo_%s"};
    int T = ntok;
    size_t NF = 1 + (size_t)T + (size_t)T * T + (size_t)T * T * T;
    E *F = malloc(NF * sizeof(E));
    if (!F) { fprintf(stderr, "oom\n"); return 1; }
    fprintf(stderr, "tokens %d forward %zu targets %d twins %d\n", T, NF, nt, ntwins);

    for (size_t pi = 0; pi < sizeof(tmpl) / sizeof(*tmpl); pi++) {
        char pre[64], pre_src[64];
        snprintf(pre, sizeof pre, tmpl[pi], dst);
        snprintf(pre_src, sizeof pre_src, tmpl[pi], src);
        uint32_t h0 = fnv_from(2166136261u, pre), h0s = fnv_from(2166136261u, pre_src);
        size_t k = 0;
        F[k++] = (E){h0, 0xffffffffu};
        for (int a = 0; a < T; a++) {
            uint32_t ha = fnv_from(h0, tok[a]);
            F[k++] = (E){ha, (uint32_t)a};
            for (int b = 0; b < T; b++) {
                uint32_t hb = fnv_from(ha, tok[b]);
                F[k++] = (E){hb, (uint32_t)(T + a * T + b)};
                for (int c = 0; c < T; c++)
                    F[k++] = (E){fnv_from(hb, tok[c]), (uint32_t)(T + T * T + (a * T + b) * T + c)};
            }
        }
        qsort(F, k, sizeof(E), cmpE);
        for (int ti = 0; ti < nt; ti++) {
            for (int d = -1; d < T; d++) {
                for (int e = -1; e < T; e++) {
                    if (d < 0 && e >= 0) break;
                    uint32_t s = tg[ti];
                    char tail[100] = "";
                    if (e >= 0) s = unfnv(s, tok[e]);
                    if (d >= 0) { s = unfnv(s, tok[d]); strcat(tail, tok[d]); }
                    if (e >= 0) strcat(tail, tok[e]);
                    size_t lo = 0, hi = k;
                    while (lo < hi) { size_t m = (lo + hi) / 2; if (F[m].st < s) lo = m + 1; else hi = m; }
                    for (size_t m = lo; m < k && F[m].st == s; m++) {
                        char head[160], full[400];
                        head_of(F[m].idx, head);
                        snprintf(full, sizeof full, "%s%s%s", pre, head, tail);
                        if (fnv_from(2166136261u, full) != tg[ti]) continue;
                        char sfx[300];
                        snprintf(sfx, sizeof sfx, "%s%s", head, tail);
                        if (is_twin(fnv_from(h0s, sfx))) printf("%u %s\n", tg[ti], full);
                    }
                    if (e < 0 && d >= 0) continue;
                    if (d < 0) break;
                }
            }
        }
    }
    free(F);
    return 0;
}
