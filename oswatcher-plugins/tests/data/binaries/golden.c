/* Source of golden.elf and golden.dll, built on Ubuntu 24.04. Without the startup files, nothing else is in them:
 *
 * printf 'V_1 { global: visible; resolved; buffer; per_thread; local: *; };' > golden.map
 * gcc -shared -nostartfiles -fPIC -O2 -fstack-protector-all -D_FORTIFY_SOURCE=2 -fcf-protection -s -Wl,-z,now \
 *     -Wl,--version-script=golden.map -Wl,-rpath,/opt/golden -o golden.elf golden.c
 *
 * printf 'EXPORTS\nvisible @5\nalias = visible\nunnamed @7 NONAME\nheap = NTDLL.RtlAllocateHeap @9\n' > golden.def
 * x86_64-w64-mingw32-gcc -shared -nostdlib -O2 -s -Wl,--no-insert-timestamp -Wl,--entry,0 -Wl,--build-id \
 *     -Wl,--pdb=golden.pdb -o golden.dll golden.c golden.def -lkernel32
 */
#ifdef _WIN32
__declspec(dllimport) unsigned long GetTickCount(void);
const unsigned short wide[] = L"golden wide string";

int unnamed(void)
{
    return wide[GetTickCount() % 10];
}

const char *visible(void)
{
    return "golden string";
}
#else
#include <stdio.h>

char buffer[64];
__thread int per_thread;
extern int optional(void) __attribute__((weak));

__attribute__((constructor)) static void start(void)
{
    per_thread = 1;
}

int visible(const char *text, int number)
{
    char local[32];
    sprintf(local, text, number);
    return puts(local) + puts("golden string");
}

static int implementation(void)
{
    return 1;
}

static int (*resolver(void))(void)
{
    return implementation;
}

int resolved(void) __attribute__((ifunc("resolver")));

__attribute__((used)) int hidden(void)
{
    return optional ? optional() : per_thread;
}
#endif
