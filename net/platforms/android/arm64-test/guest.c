// SPDX-License-Identifier: Apache-2.0 OR MIT
// PID 1 in a disposable QEMU guest. Never invoked on the development host.
#include <grp.h>
#include <linux/reboot.h>
#include <stdio.h>
#include <sys/auxv.h>
#include <sys/mount.h>
#include <sys/prctl.h>
#include <sys/reboot.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <unistd.h>

static void finish(int status) {
    printf("KNP_GUEST_STATUS=%d\n", status);
    fflush(NULL);
    reboot(LINUX_REBOOT_CMD_POWER_OFF);
    for (;;) sleep(5);
}

static int run(char *const command[], char *const env[]) {
    pid_t child = fork();
    if (child < 0) return 2;
    if (child == 0) {
        if (setgroups(0, NULL) || setgid(10001) || setuid(10001) ||
            prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)) _exit(3);
        execve(command[0], command, env);
        _exit(4);
    }
    int status;
    if (waitpid(child, &status, 0) != child || !WIFEXITED(status)) return 5;
    return WEXITSTATUS(status);
}

#define CORE "/apex/com.android.art/javalib/"
#define BOOT CORE "core-oj.jar:" CORE "core-libart.jar:" CORE "okhttp.jar:" \
    CORE "bouncycastle.jar:" CORE "apache-xml.jar:/apex/com.android.i18n/javalib/core-icu4j.jar"

static int check_art(void) {
    char *const env[] = {
        "ANDROID_ROOT=/system", "ANDROID_DATA=/data",
        "ANDROID_ART_ROOT=/apex/com.android.art",
        "ANDROID_I18N_ROOT=/apex/com.android.i18n",
        "ANDROID_TZDATA_ROOT=/apex/com.android.tzdata",
        "DEX2OATBOOTCLASSPATH=" BOOT,
        "BOOTCLASSPATH=" BOOT ":/apex/com.android.conscrypt/javalib/conscrypt.jar",
        "PATH=/apex/com.android.art/bin:/system/bin", "TZ=UTC",
        "TMPDIR=/tmp", "HOME=/tmp", NULL,
    };
    return run((char *[]) {"/apex/com.android.art/bin/dalvikvm64",
        "-Xint", "-Xusejit:false", "-Xcheck:jni", "-Xms16m", "-Xmx256m",
        "-Djava.library.path=/system/lib64", "-Djava.io.tmpdir=/tmp",
        "-cp", "/driver.dex:/client.apk", "lab.keystone.AndroidBridgeCheck", NULL}, env);
}

int main(void) {
    if (getpid() != 1 || getuid() != 0) return 1;
    setvbuf(stdout, NULL, _IONBF, 0);
    struct utsname platform;
    if (uname(&platform)) finish(6);
    printf("KNP_KERNEL=%s ARCH=%s PAGE=%lu\n", platform.release, platform.machine, getauxval(AT_PAGESZ));
    if (mount("proc", "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC, NULL)) finish(7);
    char *const env[] = {
        "ANDROID_ROOT=/system",
        "LD_LIBRARY_PATH=/apex/com.android.runtime/lib64/bionic:/system/lib64",
        "TMPDIR=/tmp", "HOME=/tmp", NULL,
    };
    int status = run((char *[]) {"/probe", "/libkeystone_android.so", NULL}, env);
    if (status) finish(status);
    status = run((char *[]) {"/tests", "--test-threads=1", NULL}, env);
    if (!status && access("/driver.dex", F_OK) == 0) status = check_art();
    finish(status);
}
