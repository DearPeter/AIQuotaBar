// AIQuotaBar launcher: embed the CPython interpreter in-process so that
// NSBundle.mainBundle() resolves to this app bundle (required for AppKit).
#include <Python.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <mach-o/dyld.h>

static int run_script(void) {
    char buf[4096];
    uint32_t size = sizeof(buf);
    if (_NSGetExecutablePath(buf, &size) != 0) {
        fprintf(stderr, "executable path too long\n");
        return 1;
    }
    char *slash = strrchr(buf, '/');
    if (slash == NULL) return 1;
    *slash = '\0';
    char script[4224];
    snprintf(script, sizeof(script), "%s/../Resources/app.py", buf);
    FILE *f = fopen(script, "r");
    if (f == NULL) { fprintf(stderr, "cannot open %s\n", script); return 1; }
    int rc = PyRun_SimpleFileExFlags(f, script, 1, NULL);
    return rc == 0 ? 0 : 1;
}

int main(int argc, char **argv) {
    wchar_t **wargv = calloc(argc + 1, sizeof(wchar_t *));
    for (int i = 0; i < argc; i++) {
        size_t n = strlen(argv[i]) + 1;
        wargv[i] = malloc(n * sizeof(wchar_t));
        mbstowcs(wargv[i], argv[i], n);
    }
    PyConfig config;
    PyConfig_InitPythonConfig(&config);
    config.parse_argv = 0;  // keep flags as sys.argv (we forward our own CLI)
    PyConfig_SetString(&config, &config.program_name, L"AIQuotaBar");
    PyConfig_SetArgv(&config, argc, wargv);
    PyStatus status = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    if (PyStatus_Exception(status)) {
        Py_ExitStatusException(status);
    }
    int rc = run_script();
    Py_Finalize();
    return rc;
}
