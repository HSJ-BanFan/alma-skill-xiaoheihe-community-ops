"""Compare product formulas with only the pinned official pure JS fragment offline.

Requires Node only as a verification instrument and an explicitly supplied static ZIP.
No SPA, fingerprint library, risk SDK, browser or network is executed.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from xhh_sdk.web_signer import sign_web_nonbrowser


def main():
    with zipfile.ZipFile(sys.argv[1]) as archive:
        raw = archive.read("evidence/creator-current.js")
    digest = hashlib.sha256(raw).hexdigest()
    assert digest == "ad3cfdd4c277099b9533494b0ec4d4f272c38140334b287ccd54db6755408768"
    source = raw.decode("utf-8")
    start = source.index("function Fw()")
    end = source.index("const $w=", source.index("function cy(e)", start))
    fragment = source[start:end]
    wrapper = '''
const fs = require('node:fs'), vm = require('node:vm'), crypto = require('node:crypto');
const fragment = fs.readFileSync(process.argv[2], 'utf8');
const cases = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const results = cases.map(input => {
 class FixedDate { getTime(){return input.milliseconds;} valueOf(){return input.milliseconds;} }
 const math = Object.create(Math); math.random = () => input.random;
 const context = vm.createContext({process:{versions:{node:'offline'}}, Date:FixedDate, Math:math,
  Xt:{MD5:v=>({toString:()=>crypto.createHash('md5').update(String(v)).digest('hex')})}});
 vm.runInContext(fragment,context,{timeout:2000});
 return vm.runInContext('g6("/account/get_qrcode_url/")',context,{timeout:2000});
});
console.log(JSON.stringify(results));
'''
    cases = [{"milliseconds": millis, "random": random} for millis in (1700000000123, 2200000000123)
             for random in (0, 0.125, 0.126, 1e-7, 1e-6, 0.10000000000000002, 0.9999999999999999)]
    with tempfile.TemporaryDirectory(prefix="xhh-offline-formula-") as folder:
        folder = Path(folder)
        (folder / "fragment.js").write_text(fragment, encoding="utf-8")
        (folder / "runner.cjs").write_text(wrapper, encoding="utf-8")
        (folder / "cases.json").write_text(json.dumps(cases), encoding="utf-8")
        result = subprocess.run(["node", str(folder / "runner.cjs"), str(folder / "fragment.js"),
                                 str(folder / "cases.json")], capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, "offline formula instrument failed"
        observed = json.loads(result.stdout)
    for case, value in zip(cases, observed):
        expected = sign_web_nonbrowser("/account/get_qrcode_url/", milliseconds=case["milliseconds"],
                                      random_value=case["random"])
        assert value == {**expected, "_time": int(expected["_time"])}, (case, value, expected)
    print(json.dumps({"ok": True, "official_sha256": digest, "formula_cases": len(cases),
                      "nonbrowser_fw": "", "rnd_present": False, "platform_acceptance": "UNVERIFIED",
                      "spa_or_fingerprint_sdk_executed": False}))


if __name__ == "__main__":
    main()
