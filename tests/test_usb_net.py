#!/usr/bin/env python3
"""The optional network over USB (install --usb-net, --usb-internet): the on-device script run for real against a
made-up configfs, the image changes, the flash gate and the front-end. No firmware, no network, no root.

    python3 tests/test_usb_net.py

What this can NOT show: that the MX5's own kernel and USB port do what the script asks. Only an MX5 can.
"""
import os, re, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT); sys.path.insert(0, HERE)
from hrpatch import app as A, backup, build as B, hybrid, recon as R, slim, stage1 as S1
import test_roundtrip as T

SCRIPT = os.path.join(ROOT, "hrpatch", "assets", "az01-usb-net.sh")
UDC = "ff580000.usb"
# the two Flex scripts, cut down to what matters: the first line and how they take the port
FLEX_AUDIO = ("#!/bin/sh\n#\n# USB audio\nmodprobe configfs &&\nsleep 1 &&\n(\n    cd /sys/kernel/config &&\n"
              "    mkdir -p usb_gadget/g1 &&\n    echo ff580000.usb >UDC\n)\n")
FLEX_STORAGE = ("#!/bin/sh\n#\n. /usr/Evil/Scripts/def_vars\n\ncd /sys/kernel/config &&\n"
                "mkdir -p usb_gadget/$usb_gadget &&\n### Enable the gadget:\necho ff580000.usb >UDC\n")


def ok(cond, what):
    assert cond, what


def shells():
    """The shells to run the script with: this computer's sh, and BusyBox's (what the MX5 has)."""
    out = [["sh"]]
    if shutil.which("busybox"):
        out.append(["busybox", "ash"])
    return out


class Pedal:
    """A made-up MX5: a folder that stands for configfs, one for /run, and `ip`, `resolvectl` and
    `logger` that write down how they were called."""
    TOOLS = ("ip", "resolvectl", "logger")

    def __init__(self, work, sh):
        self.sh = sh
        self.root = tempfile.mkdtemp(dir=work)
        self.cfg, self.run_dir = os.path.join(self.root, "usb_gadget"), os.path.join(self.root, "run")
        self.v6 = os.path.join(self.root, "ipv6")
        self.off = os.path.join(self.root, "usb-network-off.txt")
        self.calls = os.path.join(self.root, "calls")
        bindir = os.path.join(self.root, "bin")
        for d in (self.cfg, self.run_dir, bindir, os.path.join(self.v6, "usb0")):
            os.makedirs(d)
        self.write(os.path.join(self.v6, "usb0", "disable_ipv6"), "0\n")
        for tool in self.TOOLS:
            p = os.path.join(bindir, tool)
            self.write(p, f'#!/bin/sh\necho "{tool} $*" >> "{self.calls}"\n'
                          + ('case "$FAKE_IP_FAIL" in "") exit 0 ;; esac\ncase "$*" in *"$FAKE_IP_FAIL"*) exit 1 ;; esac\n'
                             if tool != "logger" else ""))
            os.chmod(p, 0o755)
        # BusyBox's shell prefers its OWN ip and logger to the ones on PATH, so the script under
        # test gets them as functions right after its first line; the rest of it is as shipped
        self.path = os.path.join(self.root, "az01-usb-net.sh")
        with open(SCRIPT, encoding="utf-8") as f:
            first, rest = f.read().split("\n", 1)
        self.write(self.path, first + "\n" + "".join(f'{t}() {{ "{bindir}/{t}" "$@"; }}\n' for t in self.TOOLS) + rest)
        os.chmod(self.path, 0o755)
        # the kernel makes these two files; here they have to be there already
        self.ours = os.path.join(self.cfg, "az01net")
        os.makedirs(os.path.join(self.ours, "functions", "ncm.usb0"))
        self.write(os.path.join(self.ours, "UDC"), "\n")
        self.ifname("usb0")
        self.env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"], AZ01_GADGETS=self.cfg,
                        AZ01_USB_NET_RUN=self.run_dir, AZ01_USB_NET_OFF=self.off, AZ01_IPV6_CONF=self.v6,
                        AZ01_USB_NET_POLL="0", FAKE_IP_FAIL="")

    @staticmethod
    def write(p, text):
        with open(p, "w") as f:
            f.write(text)

    def ifname(self, name):
        self.write(os.path.join(self.ours, "functions", "ncm.usb0", "ifname"), name + "\n")

    def gadget(self, name, holds):
        os.makedirs(os.path.join(self.cfg, name), exist_ok=True)
        self.write(os.path.join(self.cfg, name, "UDC"), (UDC if holds else "") + "\n")

    def holder(self, name="az01net"):
        with open(os.path.join(self.cfg, name, "UDC")) as f:
            return f.read().strip()

    def script(self, *args, **env):
        return subprocess.run(self.sh + [self.path, *args], env=dict(self.env, **env), capture_output=True, text=True, timeout=60)

    def ticks(self, n, **env):
        r = self.script("daemon", AZ01_USB_NET_TICKS=str(n), **env)
        ok(r.returncode == 0 and not r.stderr, f"daemon: {r.returncode} {r.stderr}")

    def said(self):
        if not os.path.exists(self.calls):
            return ""
        with open(self.calls) as f:
            return f.read()


def each_pedal(prefix):
    """Run the body once per shell, each on a fresh made-up MX5."""
    def deco(fn):
        def test():
            for sh in shells():
                work = tempfile.mkdtemp(prefix="hrtest-usbnet-")
                try:
                    fn(lambda: Pedal(work, sh))
                finally:
                    shutil.rmtree(work, ignore_errors=True)
                print(f"ok   {prefix} ({' '.join(sh)})")
        test.__name__ = fn.__name__; test.__doc__ = fn.__doc__
        return test
    return deco


@each_pedal("a free port: the network comes up, with its fixed addresses")
def test_network_comes_up_on_a_free_port(new):
    p = new()
    p.ticks(1)
    ok(p.holder() == UDC, "the gadget holds the port")
    get = lambda *f: open(os.path.join(p.ours, *f)).read().strip()
    ok(get("functions", "ncm.usb0", "dev_addr") == "02:4d:58:35:00:01" and get("functions", "ncm.usb0", "host_addr") == "02:4d:58:35:00:02", "fixed MACs")
    ok(os.path.islink(os.path.join(p.ours, "configs", "c.1", "ncm.usb0")), "the NCM function is in the configuration")
    said = p.said()
    ok([l for l in said.splitlines() if l.startswith("ip ")] == ["ip addr flush dev usb0", "ip addr add 10.77.7.1/24 dev usb0", "ip link set usb0 up"], said)
    ok(f"USB network up: {S1.USB_NET_URL} (usb0)" in said, f"the address in stage1.py is the script's: {said}")
    ok("route" not in said and "resolvectl" not in said and "internet" not in said, f"no way to the internet: {said}")
    ok(open(os.path.join(p.v6, "usb0", "disable_ipv6")).read() == "1\n", "no IPv6 on it")
    p.ticks(4)
    ok(p.said() == said, "once up, nothing more is done")
    r = p.script("stop")
    ok(r.returncode == 0 and p.holder() == "", "stop lets go of the port")
    ok(p.script().returncode == 2 and p.script("x").returncode == 2, "anything else is refused")


@each_pedal("--usb-internet: the computer is the way out, and a failure there leaves the network up")
def test_way_to_the_internet(new):
    # the address comes from the service, exactly as systemd hands it to the script
    unit = S1._usb_net_service_body(S1.USB_INTERNET)
    env = dict(re.findall(r"^Environment=(\w+)=(\S+)$", unit, re.M))
    ok(env == {"AZ01_USB_NET_GW": S1.USB_NET_COMPUTER}, f"one setting: {env}")
    ok(unit.replace(f"Environment=AZ01_USB_NET_GW={S1.USB_NET_COMPUTER}\n", "") == S1._usb_net_service_body(True)
       and "Environment" not in S1._usb_net_service_body(True), "the only difference between the two services")
    p = new(); p.ticks(1, **env)
    done = lambda: [l for l in p.said().splitlines() if not l.startswith("logger ")]
    want = ["ip addr flush dev usb0", "ip addr add 10.77.7.1/24 dev usb0", "ip link set usb0 up",
            "ip route replace default via 10.77.7.2 dev usb0", "resolvectl dns usb0 1.1.1.1 8.8.8.8"]
    ok(done() == want and "internet: through 10.77.7.2" in p.said() and "Failed" not in p.said(), p.said())
    p.ticks(3, **env); ok(done() == want, "once up, nothing more is done")
    p.script("app-begin", **env); p.ticks(6, **env)
    ok(p.holder() == UDC and done() == want * 2, f"set again when the network comes back: {p.said()}")
    for bad in ("route replace", "dns usb0"):
        p = new(); p.ticks(5, FAKE_IP_FAIL=bad, **env)
        ok(p.holder() == UDC and p.said().count("Failed: could not set up the way to the internet") == 1
           and "USB network up" in p.said(), f"{bad} fails: said once, the editor's network stays: {p.said()}")


@each_pedal("Flex holds the port: the network stays away")
def test_never_takes_a_port_flex_holds(new):
    for g in ("g1", "g2"):
        p = new(); p.gadget(g, True)
        p.ticks(5)
        ok(p.holder() == "" and p.holder(g) == UDC and "ip " not in p.said(), f"{g} keeps the port")
        p.gadget(g, False)                              # Flex let go, its folder is still there
        p.ticks(1)
        ok(p.holder() == UDC, f"{g} is done: the network takes the port")


@each_pedal("app-begin: the port is free at once, and the network waits before it comes back")
def test_app_begin_frees_the_port_at_once(new):
    p = new(); p.ticks(1)
    r = p.script("app-begin")
    ok(r.returncode == 0 and not r.stdout and not r.stderr and p.holder() == "", "released before Flex's script goes on")
    p.ticks(5)                                          # the look that sees the flag, then 4 more
    ok(p.holder() == "", "stays away while Flex's script is still working")
    p.script("app-begin"); p.ticks(6)
    ok(p.holder() == UDC, "nobody took the port: the network comes back")
    # never in the way: no gadget at all, or nowhere to write the flag, is still a quiet success
    p = new(); shutil.rmtree(p.ours)
    r = p.script("app-begin"); ok(r.returncode == 0 and not r.stderr, f"no gadget yet: {r.stderr}")
    p = new(); p.ticks(1)
    r = p.script("app-begin", AZ01_USB_NET_RUN=os.path.join(p.root, "missing"))
    ok(r.returncode == 0 and p.holder() == "", f"no /run: the port is still released (exit {r.returncode}, holder {p.holder()!r})")


@each_pedal("the off file on the HeadRush drive")
def test_off_file(new):
    p = new(); p.ticks(1); p.write(p.off, "")
    p.ticks(3)
    ok(p.holder() == "" and p.said().count("switched off by") == 1, "off: released, said once")
    os.unlink(p.off); p.ticks(1)
    ok(p.holder() == UDC, "file gone: on again")


@each_pedal("failures: the port is given back, and it does not try for ever at full speed")
def test_failures_give_the_port_back(new):
    for bad in ("addr add", "link set"):
        p = new(); p.ticks(1, FAKE_IP_FAIL=bad)
        ok(p.holder() == "" and "could not set up usb0" in p.said(), f"{bad} fails: port given back")
    for name in ("", "(unnamed net_device)", "usb0;reboot"):
        p = new(); p.ifname(name); p.ticks(1)
        ok(p.holder() == "" and "no usable interface name" in p.said() and "\nip " not in "\n" + p.said(), f"name {name!r} is refused")
    p = new(); p.ticks(10, FAKE_IP_FAIL="addr add")
    ok(p.said().count("could not set up usb0") == 3 and "trying again later" in p.said(), f"3 tries, then a pause: {p.said()}")
    probe = open(os.path.join(ROOT, "hrpatch", "assets", "az01-stage1-probe.sh"), encoding="utf-8").read()
    key = re.search(r'^PREV_KEY="(.*)"$', probe, re.M).group(1)
    ok(all(re.search(key, l) for l in p.said().splitlines() if l.startswith("logger ")), "the hardware test's report picks up every failure")
    p = new(); os.unlink(os.path.join(p.ours, "UDC")); os.mkdir(os.path.join(p.ours, "UDC"))
    p.ticks(1); ok("could not take the USB port" in p.said(), "the kernel refuses the port")


def test_flex_and_the_network_never_hold_the_port_together():
    """The race that matters: the daemon runs at speed while 'Flex' takes and drops the port again
    and again through a script with the real hook line in it."""
    for sh in shells():
        work = tempfile.mkdtemp(prefix="hrtest-usbnet-")
        try:
            p = Pedal(work, sh); p.gadget("g1", False)
            hook = p.path
            body = S1.hook_usb_port_script(FLEX_AUDIO.encode()).decode().replace(S1.USB_NET_PATH, hook)
            first, line = body.splitlines()[:2]
            ok(first == "#!/bin/sh" and line.startswith(f"[ -x {hook} ] && {hook} app-begin"), "the hook is the first thing that runs")
            flex = os.path.join(work, "flex.sh")
            Pedal.write(flex, f'{first}\n{line}\nfree() {{ read -r u < "{p.ours}/UDC"; [ -z "$u" ] || echo BOTH; }}\n'
                              f'free\nsleep 0.03\nfree\necho {UDC} > "{p.cfg}/g1/UDC"\nsleep 0.12\nfree\n'
                              f'echo "" > "{p.cfg}/g1/UDC"\n')
            d = subprocess.Popen(sh + [p.path, "daemon"], env=dict(p.env, AZ01_USB_NET_POLL="0.01", AZ01_USB_NET_HOLD="8"),
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            out, came_back = "", 0
            try:
                import time
                for _ in range(15):
                    end = time.time() + 5
                    while p.holder() != UDC and time.time() < end:
                        time.sleep(0.005)
                    came_back += p.holder() == UDC
                    r = subprocess.run(sh + [flex], env=p.env, capture_output=True, text=True, timeout=30)
                    out += r.stdout + r.stderr
            finally:
                d.kill(); err = d.communicate()[0]
            ok(out == "" and err == "", f"never both: {out!r} {err!r}")
            ok(came_back == 15, f"and the network came back every time: {came_back}")
            print(f"ok   Flex and the network never hold the port together, 15 rounds ({' '.join(sh)})")
        finally:
            shutil.rmtree(work, ignore_errors=True)


def test_hook_refuses_scripts_it_does_not_know():
    for s in (FLEX_AUDIO, FLEX_STORAGE):
        got = S1.hook_usb_port_script(s.encode()).decode()
        lines = got.splitlines(keepends=True)
        ok(lines[0] + "".join(lines[2:]) == s and "app-begin" in lines[1], "one line added, nothing else touched")
    for bad in (b"#!/bin/bash\necho ff580000.usb >UDC\n", b"#!/bin/sh\ntrue\n", FLEX_AUDIO.encode() * 2,
                S1.hook_usb_port_script(FLEX_AUDIO.encode())):
        try:
            S1.hook_usb_port_script(bad)
        except RuntimeError as e:
            ok("refusing" in str(e), str(e)); continue
        ok(False, f"must be refused: {bad[:60]!r}")
    print("ok   the hook adds one line, and refuses a script it does not know")


# --------------------------------------------------------------------------- images
def _flex_tree_with_usb(orig):
    """The synthetic Flex rootfs of test_roundtrip, plus what this feature touches."""
    def make(*a, **k):
        tree, dmp = orig(*a, **k)
        for name, body in (("usb-otg-audio-start.sh", FLEX_AUDIO), ("setup-mass-storage.sh", FLEX_STORAGE)):
            p = os.path.join(tree, "usr/Evil/Scripts", name)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            Pedal.write(p, body); os.chmod(p, 0o755)
        for name in ("flock", "ip", "logger", "resolvectl"):
            Pedal.write(os.path.join(tree, "usr/bin", name), "tool\n")
        sd = os.path.join(tree, "etc/systemd/system")
        Pedal.write(os.path.join(sd, "sshd.service"), "[Service]\nExecStart=/usr/bin/ip\n")
        os.symlink("../sshd.service", os.path.join(sd, "multi-user.target.wants", "sshd.service"))
        return tree, dmp
    return make


def _refused(fn, *words):
    try:
        fn()
    except (RuntimeError, ValueError) as e:
        ok(any(w in str(e) for w in words), f"refused, but for another reason: {e}")
        return
    ok(False, f"must be refused ({words})")


def test_image_and_flash_gate():
    for t in ("mke2fs", "debugfs", "e2fsck", "tune2fs"):
        if not shutil.which(t):
            print(f"SKIP image_and_flash_gate: {t} not found"); return
    work = tempfile.mkdtemp(prefix="hrtest-usbnet-")
    saved = (T._mk_stage1_flex_tree, S1.KNOWN_FLEX_ROOTFS_SHA256, set(R.KNOWN_STOCK_ROOTFS_SHA256))
    try:
        T._mk_stage1_flex_tree = _flex_tree_with_usb(saved[0])
        fx = os.path.join(work, "updaters"); os.makedirs(fx)
        flex, flex_sha, mx5, mx5_sha = T._synthetic_installer_pair(fx)
        S1.KNOWN_FLEX_ROOTFS_SHA256 = flex_sha
        R.register_known_stock_rootfs(mx5_sha)
        img = {}
        for net in (False, True, S1.USB_INTERNET):
            out = os.path.join(work, f"net-{net}.img")
            B.build_one(flex, mx5, out, "live", usb_net=net)
            img[net] = out + ".rootfs.img"
        plain, net = slim.capture_metadata(img[False]), slim.capture_metadata(img[True])
        sshd = "/etc/systemd/system/multi-user.target.wants/sshd.service"
        ok(set(net) - set(plain) == {S1.USB_NET_PATH, f"/etc/systemd/system/{S1.USB_NET_SERVICE}", S1.USB_NET_LINK}, "exactly three files added")
        ok(set(plain) - set(net) == {sshd}, "exactly one removed: the SSH server's enable link")
        changed = [p for p in plain if p in net and (plain[p] != net[p] or ((plain[p][2] & 0o170000) == 0o100000 and "/Evil/Scripts/" in p
                   and hybrid._cat(img[False], p) != hybrid._cat(img[True], p)))]
        ok(sorted(changed) == sorted(S1.USB_PORT_SCRIPTS), f"exactly the two USB scripts changed, owner and mode kept: {changed}")
        ok(all(net[p] == plain[p] for p in S1.USB_PORT_SCRIPTS), "owner and mode")
        ident = lambda i: hybrid._cat(i, S1.BUILD_ID_PATH).strip()
        import hashlib
        ok(ident(img[False]) == "live-" + hashlib.sha256(f"live:{flex_sha}".encode()).hexdigest()[:12], "the normal firmware's build id is as it always was")
        ok(ident(img[True]) != ident(img[False]) and ident(img[True]).startswith("live-"), "its own build id")
        ok(R.read_flash_sidecar(img[True]).get("usb_net") is True and "usb_net" not in R.read_flash_sidecar(img[False]), "the sidecar says which one it is")
        gate = lambda i, n: B.assert_stage1_matches_reference(i, flex, mx5, "live", swap_logo=True, usb_net=n)
        gate(img[True], True); gate(img[False], False)
        _refused(lambda: gate(img[True], False), "UNEXPECTED")
        _refused(lambda: gate(img[False], True), "Missing")
        _refused(lambda: B.build_one(flex, mx5, os.path.join(work, "d.img"), "diag", usb_net=True), "live image only")
        inet, unit = img[S1.USB_INTERNET], f"/etc/systemd/system/{S1.USB_NET_SERVICE}"
        meta = slim.capture_metadata(inet)
        files = lambda i, m: {p: backup._dump_bytes(i, p) for p, (_u, _g, mode) in m.items() if (mode & 0o170000) == 0o100000}
        a, b = files(img[True], net), files(inet, meta)
        ok(meta == net and sorted(p for p in a if a[p] != b[p]) == sorted([unit, S1.BUILD_ID_PATH]), "--usb-internet: only the service and the build id differ")
        ok(len({ident(i) for i in img.values()}) == 3 and R.read_flash_sidecar(inet).get("usb_net") == S1.USB_INTERNET, "its own build id and sidecar")
        gate(inet, S1.USB_INTERNET)
        _refused(lambda: gate(inet, True), unit)
        _refused(lambda: gate(img[True], S1.USB_INTERNET), unit)
        _refused(lambda: gate(inet, False), "UNEXPECTED")
        _refused(lambda: S1.assert_usb_net(inet), "not the shipped service")
        _refused(lambda: S1.assert_usb_net(img[True], S1.USB_INTERNET), "not the shipped service")
        print("ok   the image holds exactly the listed changes, and the flash gate tells the three firmwares apart")

        def tampered(lines):
            bad = os.path.join(work, "bad.img"); shutil.copyfile(img[True], bad)
            slim._run_debugfs_script(bad, lines); return bad
        other = os.path.join(work, "other"); Pedal.write(other, FLEX_AUDIO)
        a = S1.USB_PORT_SCRIPTS[0]
        for lines, word in (([f'rm "{a}"', f'write "{other}" "{a}"'], "let go of the port"),
                            ([f'rm "{S1.USB_NET_PATH}"', f'write "{other}" "{S1.USB_NET_PATH}"', f'sif "{S1.USB_NET_PATH}" mode 0100755'], "not the shipped script"),
                            ([f'sif "{S1.USB_NET_PATH}" mode 0100644'], "owner/mode"),
                            ([f'rm "{S1.USB_NET_LINK}"'], "missing"),
                            ([f'symlink "{sshd}" "../sshd.service"'], "SSH server")):
            _refused(lambda: S1.assert_usb_net(tampered(lines)), word)
        print("ok   a hook, script, service or SSH link that is not as it should be is refused")
    finally:
        T._mk_stage1_flex_tree, S1.KNOWN_FLEX_ROOTFS_SHA256 = saved[0], saved[1]
        R.KNOWN_STOCK_ROOTFS_SHA256.clear(); R.KNOWN_STOCK_ROOTFS_SHA256.update(saved[2])
        shutil.rmtree(work, ignore_errors=True)


def test_front_end_keeps_the_three_firmwares_apart():
    """Its own file, its own receipt name, usb_net handed to the build AND the gate; and a normal
    install asks for none of it."""
    from hrpatch import receipt as RC
    work = tempfile.mkdtemp(prefix="hrtest-usbnet-")
    saved = (B.build_one, B.assert_stage1_matches_reference, RC.save_receipt)
    seen = []
    try:
        def build_one(flex, mx5, out, mode, **k):
            Pedal.write(out + ".rootfs.img", "x"); seen.append(("build", os.path.basename(out), k["usb_net"]))
        B.build_one = build_one
        B.assert_stage1_matches_reference = lambda img, *a, **k: seen.append(("gate", os.path.basename(img), k["usb_net"]))
        RC.save_receipt = lambda img, mode, *a: seen.append(("receipt", os.path.basename(img), mode))
        ui = A.UI(logger=None)
        for net in (False, True, S1.USB_INTERNET):
            A._build_or_reuse(ui, "flex", "mx5", work, "live", **({"usb_net": net} if net else {}))
    finally:
        B.build_one, B.assert_stage1_matches_reference, RC.save_receipt = saved
        shutil.rmtree(work, ignore_errors=True)
    ok(seen == [("build", "live.img", False), ("gate", "live.img.rootfs.img", False), ("receipt", "live.img.rootfs.img", "live"),
                ("build", "live-usb-net.img", True), ("gate", "live-usb-net.img.rootfs.img", True),
                ("receipt", "live-usb-net.img.rootfs.img", "live+usb-net"),
                ("build", "live-usb-internet.img", "internet"), ("gate", "live-usb-internet.img.rootfs.img", "internet"),
                ("receipt", "live-usb-internet.img.rootfs.img", "live+usb-internet")], seen)
    print("ok   the three firmwares have their own file and receipt")


def test_install_asks_for_it_only_with_the_option():
    """The real install flow up to the build: --usb-net or --usb-internet is said on screen and handed
    on; without them the call is exactly what it always was."""
    import contextlib, io
    names = ("_confirm_headrush_updater_ran", "_ensure_tools", "_get_both_installers", "_check_free_space", "_build_or_reuse")
    saved = {n: getattr(A, n) for n in names}
    saved_ask = A.UI.ask_word
    got = []
    work = tempfile.mkdtemp(prefix="hrtest-usbnet-")
    def build(*a, **k):
        got.append((a[4:], k)); raise A.AppAbort()
    try:
        A._confirm_headrush_updater_ran = lambda ui: True
        A._ensure_tools = A._check_free_space = lambda *a, **k: None
        A._get_both_installers = lambda ui: ("flex", "mx5")
        A._build_or_reuse = build
        A.UI.ask_word = lambda self, *a, **k: "skip"
        out = []
        for opts in ([], ["--usb-net"], ["--usb-internet"], ["--usb-net", "--usb-internet"]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ok(A.install(opts + ["--build-dir", work]) == 1, "stopped at the build")
            out.append(buf.getvalue())
    finally:
        for n, f in saved.items():
            setattr(A, n, f)
        A.UI.ask_word = saved_ask
        shutil.rmtree(work, ignore_errors=True)
    inet = (("live",), {"usb_net": S1.USB_INTERNET})
    ok(got == [(("live",), {}), (("live",), {"usb_net": True}), inet, inet], got)
    ok("EXPERIMENTAL" not in out[0] and "--usb-" not in out[0], "a normal install says nothing about it")
    ok("EXPERIMENTAL" in out[1] and "internet" not in out[1] and all("With --usb-internet" in o for o in out[2:]), "each says what it is")
    print("ok   install hands the option to the build, and a normal install is unchanged")


def test_app_install_type_is_the_first_step_and_hands_the_option_to_the_build():
    """In the desktop app the first Upgrade step asks how to install. Picking USB network gets app
    wording (no terminal flags), a clickable USB network guide link, and usb_net=True handed to the
    build; Standard install passes nothing."""
    import io, json, sys
    names = ("_confirm_headrush_updater_ran", "_ensure_tools", "_get_both_installers", "_check_free_space", "_build_or_reuse")
    saved = {n: getattr(A, n) for n in names}
    saved_stdin, saved_stdout = sys.stdin, sys.stdout
    got, results = [], {}
    work = tempfile.mkdtemp(prefix="hrtest-usbnet-")
    def build(*a, **k):
        got.append((a[4:], k)); raise A.AppAbort()
    try:
        A._confirm_headrush_updater_ran = lambda ui: True
        A._ensure_tools = A._check_free_space = lambda *a, **k: None
        A._get_both_installers = lambda ui: ("flex", "mx5")
        A._build_or_reuse = build
        for label, want in (("Standard install", None), ("USB network", True),
                            ("USB network + internet", S1.USB_INTERNET)):
            out = io.StringIO()
            answers = [{"id": 1, "answer": label}, {"id": 2, "answer": "skip"}]
            sys.stdin = io.StringIO("".join(json.dumps(a) + "\n" for a in answers))
            sys.stdout = out
            try:
                rc = A.install(["--json", "--build-dir", work])
            finally:
                sys.stdin, sys.stdout = saved_stdin, saved_stdout
            events = [json.loads(l) for l in out.getvalue().splitlines() if l.strip()]
            results[label] = (rc, events, want)
    finally:
        for n, f in saved.items():
            setattr(A, n, f)
        shutil.rmtree(work, ignore_errors=True)
    want_got = [(("live",), {}), (("live",), {"usb_net": True}), (("live",), {"usb_net": S1.USB_INTERNET})]
    ok(got == want_got, f"each choice handed to the build: {got}")
    for label, (rc, events, want) in results.items():
        text = "\n".join(e.get("text", "") for e in events)
        prompts = [e for e in events if e["event"] == "prompt"]
        ok(rc == 1 and prompts and prompts[0]["accept"][0] == "Standard install"
           and prompts[0]["accept"][-1] == "USB network + internet",
           f"{label}: the first prompt offers the three install types")
        ok("1 of 5 - Install type" in text and "2 of 5 - Your HeadRush updaters" in text,
           f"{label}: install type is step 1, updaters are step 2")
    rc, events, _ = results["USB network"]
    text = "\n".join(e.get("text", "") for e in events)
    ok("Remote Editor over USB is on" in text and "--usb-" not in text and "docs/USB-NETWORK.md" not in text,
       "app wording uses no terminal flags or raw doc paths")
    links = [(e["text"][sp[0]:sp[1]], sp[3]) for e in events for sp in e.get("spans", []) if sp[2] == "link"]
    ok(("USB network guide", A.LINKS["USB network guide"]) in links, f"the guide is clickable: {links}")
    ok("Remote Editor over USB is on" not in "\n".join(e.get("text", "") for e in results["Standard install"][1]),
       "standard install says nothing about the optional network")
    print("ok   install type is the first app step, and each choice reaches the build")


def test_docs_say_what_the_script_does():
    doc = open(os.path.join(ROOT, "docs", "USB-NETWORK.md"), encoding="utf-8").read()
    sh = open(SCRIPT, encoding="utf-8").read()
    for name in ("MAC_HOST", "OFF_FILE", "ADDR"):
        v = re.search(rf'^{name}="?(?:\$\{{\w+:-)?([^"}}\n]+)', sh, re.M).group(1)
        v = {"OFF_FILE": os.path.basename(v), "ADDR": v.split("/")[0]}.get(name, v)
        ok(v.lower() in doc.lower(), f"docs/USB-NETWORK.md does not mention {name} = {v}")
    ok(S1.USB_NET_URL in doc and "--usb-net" in doc and "--usb-internet" in doc, "the address and the options")
    ok(f"ipv4.addresses {S1.USB_NET_COMPUTER}/24" in doc, "the computer's address is the one the MX5 goes out through")
    ok("USB_NET_FUNC=ncm.usb0" in sh and "ecm.usb0" not in sh, "the card is CDC NCM, which Windows 11 supports")
    ok("Windows 11" in doc and "UsbNcm" in doc and "10.77.7.2" in doc, "the guide has the Windows 11 setup")
    ok("1.1.1.1" in doc and "8.8.8.8" in doc and "New-NetNat" in doc, "the guide documents public DNS and Windows NAT")
    ok("Internet Connection Sharing" in doc and "ScopeAddress" in doc and "Invalid class" in doc,
       "the guide documents the ICS fallback when NetNat is missing")
    from hrpatch import usb_net_host as U
    ok(U.WINDOWS_SCRIPT_NAME in doc and "-Undo" in doc, "the guide documents the generated Windows script")
    print("ok   the documentation has the script's own addresses and file name")


def test_windows_setup_script_is_saved_and_started_at_the_end_of_a_usb_network_install():
    """On Windows a finished USB-network install saves MX5 USB network.ps1, tells the app about
    it, and starts it once through the Administrator prompt (hidden, result file); a cancelled
    prompt or a card not seen yet is reported without failing the install. Other computers and a
    standard install save and start nothing."""
    import io, json
    from hrpatch import hostos, usb_net_host as U
    names = ("_confirm_headrush_updater_ran", "_ensure_tools", "_get_both_installers",
             "_check_free_space", "_build_or_reuse", "_wait_for_mx5", "_load_unlock", "_flash_with_timer")
    saved = {n: getattr(A, n) for n in names}
    saved_win, saved_in, saved_out = hostos.IS_WINDOWS, sys.stdin, sys.stdout
    work = tempfile.mkdtemp(prefix="hrtest-usbnet-win-")
    runs = []
    behavior = {"started": True, "code": 0, "result": "ok"}

    def fake_elevated(argv, timeout_ms=180000):
        runs.append((list(argv), timeout_ms))
        if behavior["result"] is not None:
            with open(argv[argv.index("-ResultFile") + 1], "w", encoding="ascii") as f:
                f.write(behavior["result"])
        return behavior["started"], behavior["code"]

    saved_run = U._run_elevated
    try:
        U._run_elevated = fake_elevated
        A._confirm_headrush_updater_ran = lambda ui: True
        A._ensure_tools = lambda ui: None
        A._get_both_installers = lambda ui: ("flex", "mx5")
        A._check_free_space = lambda *a, **k: None
        A._build_or_reuse = lambda *a, **k: ("live.img.rootfs.img", "0" * 64, 1)
        A._wait_for_mx5 = lambda ui: None
        A._load_unlock = lambda ui, mx5: None
        A._flash_with_timer = lambda *a, **k: None

        def run(win, flags, outdir, answers):
            hostos.IS_WINDOWS = win
            os.makedirs(outdir, exist_ok=True)
            out = io.StringIO()
            sys.stdin = io.StringIO("".join(json.dumps({"id": i + 1, "answer": a}) + "\n" for i, a in enumerate(answers)))
            sys.stdout = out
            try:
                rc = A.install(["--json", "--build-dir", work, "--network-dir", outdir] + flags)
            finally:
                sys.stdout = saved_out
            ev = [json.loads(l) for l in out.getvalue().splitlines() if l.strip()]
            return rc, ev

        net = os.path.join(work, "net-win")
        rc, ev = run(True, ["--usb-net"], net, ["yes", "skip", "FLASH"])
        text = "\n".join(e.get("text", "") for e in ev)
        path = os.path.join(net, U.WINDOWS_SCRIPT_NAME)
        ok(rc == 0 and os.path.isfile(path), f"Windows USB-network install saves the script: {text[-800:]}")
        body = open(path, encoding="utf-8").read()
        ok(body == U.windows_script(True) and body.isascii(), "the saved script is the shipped PowerShell script")
        ok("$ShareDefault = $false" in body, "a USB network (no internet) install does not turn on sharing")
        ok(U.WINDOWS_SCRIPT_NAME == "MX5 USB network.ps1", "the script name")
        for want in ("New-NetIPAddress", "Set-NetIPInterface", "UsbNcm", "10.77.7.2", "10.77.7.1",
                     "-Undo", "RunAs", "HeadRush Remote", "-ResultFile", "Set-Result", "'ok'", "'no-card'",
                     "New-NetNat", "10.77.7.0/24"):
            ok(want in body, f"the script has {want}")
        ok("Windows network setup script saved." in text and U.WINDOWS_SCRIPT_NAME in text, "the screen says a script was saved")
        ok("Windows will now ask for Administrator permission" in text and "Done." in text and "10.77.7.2" in text
           and "http://10.77.7.1" in text, "the screen reports the Administrator run and the result")
        ok("HeadRush Cloud and TONE3000 need the USB network + internet install option." in text
           and "--usb-internet" not in text, "a local-only install points to the internet option in app wording")
        ok("./mx5-flex" not in text and "run: " not in text, "app wording")
        fe = [e for e in ev if e["event"] == "file"]
        ok(fe == [{"v": 1, "event": "file", "path": path, "what": "network"}], f"the app can show the script: {fe}")
        ok(len(runs) == 1 and runs[0][0][0] == "powershell.exe" and runs[0][0][1:3] == ["-NoProfile", "-NonInteractive"]
           and "-NoPause" in runs[0][0] and "-ResultFile" in runs[0][0] and "-WaitSeconds" in runs[0][0]
           and path in runs[0][0] and runs[0][1] == (90 + 45) * 1000, f"one hidden elevated run: {runs}")
        js = open(os.path.join(ROOT, "desktop", "ui", "app.js"), encoding="utf-8").read()
        ok('"Show the network script"' in js and '"Show the report file"' in js, "the app has a button for the script")

        # USB network + internet: the saved script also turns on forwarding + Windows NAT, and its
        # result reports that HeadRush Cloud and TONE3000 are ready
        runs.clear(); behavior.update(started=True, code=0, result="ok-internet")
        inet_dir = os.path.join(work, "net-internet")
        rc, ev = run(True, ["--usb-internet"], inet_dir, ["yes", "skip", "FLASH"])
        inet_path = os.path.join(inet_dir, U.WINDOWS_SCRIPT_NAME)
        inet_body = open(inet_path, encoding="utf-8").read()
        inet_text = "\n".join(e.get("text", "") for e in ev)
        ok(rc == 0 and inet_body == U.windows_script(S1.USB_INTERNET)
           and "$ShareDefault = $true" in inet_body and inet_body != U.windows_script(True),
           "the internet firmware gets the sharing script")
        for want in ("Enable-UsbInternet", "New-NetNat", "MSFT_NetNat", "Enable-UsbInternetIcs",
                     "HNetCfg.HNetShare", "ScopeAddress", "Restore-IcsScope",
                     "-Forwarding Enabled", "10.77.7.0/24", "Get-InternetAdapter", "ok-internet", "share-error"):
            ok(want in inet_body, f"the sharing script has {want}")
        ok(len(runs) == 1 and "Internet sharing script saved." not in inet_text
           and "shares this computer's internet with it" in inet_text
           and "HeadRush Cloud and TONE3000 should work now." in inet_text
           and "run: " not in inet_text, f"the internet install reports sharing: {inet_text[-500:]}")

        # sharing could not be turned on (e.g. Windows NAT unavailable): IP is set, told clearly
        runs.clear(); behavior.update(started=True, code=1, result="share-error")
        se_dir = os.path.join(work, "net-share-error")
        rc, ev = run(True, ["--usb-internet"], se_dir, ["yes", "skip", "FLASH"])
        se_text = "\n".join(e.get("text", "") for e in ev)
        ok(rc == 0 and "internet sharing could not be turned on" in se_text
           and "Start the saved script as Administrator" in se_text and "should work now" not in se_text,
           f"a sharing error is explained: {se_text[-500:]}")

        # the Administrator prompt is cancelled: install still succeeds, the script is there to rerun
        runs.clear(); behavior.update(started=False, code=None, result=None)
        net2 = os.path.join(work, "net-cancel")
        rc, ev = run(True, ["--usb-net"], net2, ["yes", "skip", "FLASH"])
        text = "\n".join(e.get("text", "") for e in ev)
        ok(rc == 0 and os.path.isfile(os.path.join(net2, U.WINDOWS_SCRIPT_NAME)) and len(runs) == 1,
           "cancelled prompt: install finished and the script is saved")
        ok("Administrator permission was not given" in text and "not set" in text and "Done." not in text,
           f"cancelled prompt is reported: {text[-600:]}")
        ok({e["what"]: e["path"] for e in ev if e["event"] == "file"} ==
           {"network": os.path.join(net2, U.WINDOWS_SCRIPT_NAME)}, "and the app can still show the script")

        # the card was not there within the wait: told clearly, and the saved script can be rerun
        runs.clear(); behavior.update(started=True, code=1, result="no-card")
        net3 = os.path.join(work, "net-nocard")
        rc, ev = run(True, ["--usb-net"], net3, ["yes", "skip", "FLASH"])
        text = "\n".join(e.get("text", "") for e in ev)
        ok(rc == 0 and "was not found yet" in text and "USB Audio" in text and "run the saved script" in text
           and "Done." not in text, f"no card yet is reported: {text[-600:]}")

        # Linux/macOS: nothing saved and no elevated run
        runs.clear(); behavior.update(started=True, code=0, result="ok")
        nix = os.path.join(work, "net-linux")
        rc, ev = run(False, ["--usb-net"], nix, ["yes", "skip", "FLASH"])
        ok(rc == 0 and os.listdir(nix) == [] and not runs and not [e for e in ev if e["event"] == "file"],
           "on Linux and macOS nothing is saved or started")

        # a standard install on Windows: no network script, no prompt
        runs.clear()
        std = os.path.join(work, "net-std")
        rc, ev = run(True, [], std, ["Standard install", "yes", "skip", "FLASH"])
        ok(rc == 0 and os.listdir(std) == [] and not runs and not [e for e in ev if e["event"] == "file"],
           "a standard install saves and starts no network script")
        print("ok   Windows saves and starts the PowerShell setup script at the end of a USB-network install")
    finally:
        U._run_elevated = saved_run
        for n, f in saved.items():
            setattr(A, n, f)
        hostos.IS_WINDOWS = saved_win
        sys.stdin, sys.stdout = saved_in, saved_out
        shutil.rmtree(work, ignore_errors=True)


TESTS = [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    passed, named, other, failed = T.run_all(TESTS, allowed={})
    print("-" * 60)
    if failed or other:
        print(f"{len(passed)} passed, {len(failed)} FAILED {failed}, {len(other)} SKIPPED {other} — NOT a full pass")
        raise SystemExit(1)
    print(f"ALL {len(passed)} USB NETWORK TESTS PASSED")
