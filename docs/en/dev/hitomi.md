# 🔐 Hitomi Encryption/Decryption Updates

Hitomi's image routing is dynamically controlled by remote scripts: in `gg.js`, `b` (timestamp directory) and `m` (sharding case list) change frequently, while `common.js` defines the URL assembly behavior as the source of truth.

When image downloads fail, send the prompt below to an AI agent so it compares the latest live JS against the local Python implementation and syncs any updates.

#### Prerequisites

Live `gg.js` (`https://ltn.gold-usergeneratedcontent.net/gg.js`),  
Live `common.js` (`https://ltn.gold-usergeneratedcontent.net/common.js`),  
Test reference: `test/analyze/hitomi/` (historical `gg.js` / `common.js` snapshots and sample data).

::: details prompt

```text
You are a backend engineer familiar with Python and JavaScript reverse-engineering mappings. Automatically update the Hitomi image URL encryption/decryption logic in this project; the target file is `utils/website/hitomi/__init__.py`.

Strictly execute the following six stages and output a brief conclusion after each stage.

## JS → Python Mapping Table

| JS (common.js / gg.js) | Python | Location |
|---|---|---|
| `gg.m(g)` | `gg.m(g)` | `__init__.py` `gg` class |
| `gg.s(h)` | `gg.s(h)` | `__init__.py` `gg` class |
| `gg.b` | `gg.b` | `__init__.py` `gg` class |
| `subdomain_from_url(url,base,dir)` | `Decrypt.subdomain_from_url(base,img_type,gg_s)` | `__init__.py` `Decrypt` inner class |
| `full_path_from_hash(hash)` | `Decrypt.full_path_from_hash(img_hash,gg_s)` | `__init__.py` `Decrypt` inner class |
| `real_full_path_from_hash(hash)` | `Decrypt.real_full_path_from_hash(img_hash,img_type,preview)` | `__init__.py` `Decrypt` inner class |
| `url_from_hash(...)` | `HitomiUtils.get_img_url(...)` | `__init__.py` `HitomiUtils` |

====================
[Stage 1: Fetch Live Scripts]
====================
1. Fetch the latest two scripts:
   - https://ltn.gold-usergeneratedcontent.net/gg.js
   - https://ltn.gold-usergeneratedcontent.net/common.js
2. Record the fetch timestamp (UTC) and source URLs
3. If fetching fails, retry; if it still fails, stop and output a "Network Fetch Failure Diagnosis"

============================
[Stage 2: Structural Contract Check (Mandatory)]
============================
Verify whether `gg.js` and `common.js` still satisfy the structural contract for automated updates:

A. `gg.js` contract
- Contains a `gg = { ... }` object
- Contains the three core members: `m(g)`, `s(h)`, and `b`
- `m(g)` semantics are still recognizable (typically `switch-case` + `default`; treat as unrecognizable if rewritten to `if/else` or obfuscated)
- `s(h)` still has recognizable last-3-char hash transformation logic (typically `/(..)(.)$/`)
- `b` still has a recognizable timestamp path (typically `'##########/'`)

B. `common.js` contract
- Functions can be located: `subdomain_from_url`, `full_path_from_hash`, `real_full_path_from_hash`, `url_from_hash` / `url_from_url_from_hash`
- Core URL construction rules can be extracted (subdomain, path assembly, extension handling)

**If either contract is unrecognizable (heavy obfuscation, structural rewrite, or indeterminate semantics), stop modifying code immediately, output an "Unrecognizable Structure Diagnostic Report", and do not submit code changes.**

======================================
[Stage 3: Align Python Logic (`gg` + `Decrypt`)]
======================================
Based on live JS ground truth, align `utils/website/hitomi/__init__.py` item by item:

1. `gg` class
   - Whether `m_cases` extraction logic is still accurate
   - Whether `b` extraction logic is precise (avoid falsely matching arbitrary 10-digit numbers)
   - Whether `s(h)` transformation rules match JS exactly
   - Whether exception handling is clear (match failures must raise diagnostic errors)

2. `Decrypt` + `get_img_url`
   - Whether `subdomain_from_url` computes the exact same subdomain as JS
   - Whether `full_path_from_hash` matches JS path rules
   - Whether `real_full_path_from_hash` matches JS regex replacement
   - Whether `get_img_url` accurately maps `url_from_hash` / `url_from_url_from_hash` behavior

Modify only necessary code; do not perform unrelated refactoring.

======================================
[Stage 4: `m()` Semantic Consistency Verification (Critical)]
======================================
Explicitly verify that Python `m()` matches JS `gg.m()` semantics, especially checking for inversion bugs:

- Typical JS semantics: `default=1`, matched `case => 0`
- Verify Python matches this exact behavior
- Cross-check at least two `g` values against ground truth: one matching a `case`, and one not matching any `case`
- Verify subdomain routing is not swapped (`w1`/`w2` or `a1`/`a2`)

If any semantic inversion (in-case/out-case swap) is found, treat it as a mandatory fix.

======================================
[Stage 5: End-to-End Regression Test (Must Pass)]
======================================
Run: `python test/analyze/hitomi/test_flow.py`

`test_flow.py` covers the full pipeline: Init → Fetch nozomi → Fetch gallery → Build URL → Download image → PIL Verify.

Requirements:
- All 6/6 steps must pass before claiming completion
- On failure, report the failing step, root cause, and fix action, then re-test until passing
- Never claim "completed without testing" or "theoretically passing"

======================================
[Stage 6: Output Change Report]
======================================
The final report must include:
1. List of modified files (usually only `utils/website/hitomi/__init__.py`)
2. The JS basis for each change (which rule from `gg.js` or `common.js`)
3. `m()` semantic verification results (including in-case / out-case comparison conclusions)
4. Regression test results (paste `[1/6]...[6/6]` output summary)
5. Risks and follow-up recommendations

====================
[Hard Constraints]
====================
- Only modify necessary code; do not break existing functionality
- Keep code comments in Chinese and match the existing file's code style
- Every change must explain which JS change it corresponds to
- Do not report "completed" until `python test/analyze/hitomi/test_flow.py` reaches 6/6
- If a stop condition is triggered, output only the diagnostic report and make no code changes
```

:::
