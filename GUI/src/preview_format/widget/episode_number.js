/**
 * episode_number.js — single source for episode-number extraction (manga + fix previews).
 *
 * Mirrors Python `utils/middleware/presets/d2_episode_diff.py:_section_num`:
 * `_SECTION_RE = re.compile(r".*?(\d+\.?\d*)")` over a Unicode-Nd-digit world.
 * Python `\d` matches Nd; JS `\d` does not, so every Nd char is first normalized
 * to its ASCII digit value, then the same ASCII regex runs. Dot stays ASCII-only
 * (full-width `．` is not in the regex — same as Python).
 *
 * Zero dependencies. Loaded before preview_episode.js; node can require() it.
 */
(() => {
  'use strict';

  // Contiguous Nd blocks beyond ASCII 0-9: [firstCodePoint, baseValue].
  // value = code - firstCodePoint + baseValue (per Unicode Numeric_Type=Decimal).
  // All 64 Unicode Nd ranges (Unicode 15.1) expressed as 68 decade blocks:
  // 63 ranges are one ten-digit block each; the math range 0x1D7CE-0x1D7FF is
  // split into its five sub-blocks so the [first, first+9] lookup stays
  // uniform.
  const ND_BLOCKS = [
    [0x0030, 0], // ASCII 0-9 (also fast-pathed in ndDigitValue)
    [0x0660, 0], // Arabic-Indic ٠-٩
    [0x06F0, 0], // Extended Arabic-Indic ۰-۹
    [0x07C0, 0], // Nko ߀-߉
    [0x0966, 0], // Devanagari ०-९
    [0x09E6, 0], // Bengali ০-৯
    [0x0A66, 0], // Gurmukhi ੦-੯
    [0x0AE6, 0], // Gujarati ૦-૯
    [0x0B66, 0], // Oriya ୦-୯
    [0x0BE6, 0], // Tamil ௦-௯
    [0x0C66, 0], // Telugu ౦-౯
    [0x0CE6, 0], // Kannada ೦-೯
    [0x0D66, 0], // Malayalam ൦-൯
    [0x0DE6, 0], // Sinhala ෦-෯
    [0x0E50, 0], // Thai ๐-๙
    [0x0ED0, 0], // Lao ໐-໙
    [0x0F20, 0], // Tibetan ༠-༩
    [0x1040, 0], // Myanmar ၀-၉
    [0x1090, 0], // Myanmar Shan ႐-႑
    [0x17E0, 0], // Khmer ០-៩
    [0x1810, 0], // Mongolian ᠐-᠙
    [0x1946, 0], // Limbu ᥆-᥏
    [0x19D0, 0], // New Tai Lue ᧐-᧙
    [0x1A80, 0], // Tai Tham Hora ᪀-᪉
    [0x1A90, 0], // Tai Tham Tham ᪐-᪙
    [0x1B50, 0], // Balinese ᭐-᭙
    [0x1BB0, 0], // Batak ᭐-᭙
    [0x1C40, 0], // Lepcha ᱀-᱉
    [0x1C50, 0], // Ol Chiki ᱐-᱙
    [0xA620, 0], // Vai ꘠-꘩
    [0xA8D0, 0], // Saurashtra ꣐-꣙
    [0xA900, 0], // Kayah Li ꤀-꤉
    [0xA9D0, 0], // Javanese ꧐-꧙
    [0xA9F0, 0], // Myanmar Tai Laing ꧰-꧹
    [0xAA50, 0], // Cham ꩐-꩙
    [0xABF0, 0], // Meetei Mayek ꯰-꯹
    [0xFF10, 0], // Fullwidth ０-９
    [0x104A0, 0], // Osage 𐒰-𐒩
    [0x10D30, 0], // Hanifi Rohingya 𐴰-𐴹
    [0x11066, 0], // Brahmi 𑁦-𑁯
    [0x110F0, 0], // Sora Sompeng 𑃰-𑃹
    [0x11136, 0], // Chakma 𑄶-𑄿
    [0x111D0, 0], // Sharada 𑇐-𑇙
    [0x112F0, 0], // Takri 𑘰-𑘹
    [0x11450, 0], // Newa 𑑐-𑑙
    [0x114D0, 0], // Tirhuta 𑓐-𑓙
    [0x11650, 0], // Modi 𑘀-𑘉
    [0x116C0, 0], // Khudawadi 𑛀-𑛉
    [0x11730, 0], // Ahom 𑜰-𑜹
    [0x118E0, 0], // Warang Citi 𑢠-𑢩
    [0x11950, 0], // Dives Akuru 𑥐-𑥙
    [0x11C50, 0], // Marchen 𑱐-𑱙
    [0x11D50, 0], // Masaram Gondi 𑵐-𑵙
    [0x11DA0, 0], // Nandinagari 𑶠-𑶩
    [0x11F50, 0], // Kawi 𑗏-𑖉
    [0x16A60, 0], // Miao 𖫠-𖫩
    [0x16AC0, 0], // Tangut 𖘠-𖘩
    [0x16B50, 0], // Pahawh Hmong 𖭐-𖭙
    [0x1D7CE, 0], // Math bold 𝟎-𝟗
    [0x1D7D8, 0], // Math bold italic 𝟘-𝟡
    [0x1D7E2, 0], // Math sans 𝟢-𝟫
    [0x1D7EC, 0], // Math sans bold 𝟬-𝟳
    [0x1D7F6, 0], // Math sans italic bold 𝟴-𝟿
    [0x1E140, 0], // Nyiakeng Puachue Hmong 𞄐-𞄙
    [0x1E2F0, 0], // Wancho 𞋰-𞋹
    [0x1E4F0, 0], // Mende Kikakui 𞱰-𞱹
    [0x1E950, 0], // Adlam 𞥐-𞥙
    [0x1FBF0, 0], // Segmented 🄀-🄉
  ];

  function ndDigitValue(code) {
    if (code >= 0x30 && code <= 0x39) {
      return code - 0x30;
    }
    for (const [first, base] of ND_BLOCKS) {
      if (code >= first && code <= first + 9) {
        return code - first + base;
      }
    }
    return null;
  }

  // Python `\d` == Unicode Nd: normalize every Nd char to its ASCII digit.
  function normalizeNd(name) {
    let out = '';
    for (const ch of String(name)) {
      const value = ndDigitValue(ch.codePointAt(0));
      out += value === null ? ch : String(value);
    }
    return out;
  }

  // Python `_section_num`: falsy or no match -> None, else parseFloat of first
  // `\d+\.?\d*` chunk. Explicit "no number" is null — never [] and never NaN.
  function parseSectionNum(name) {
    if (!name) {
      return null;
    }
    const m = /(\d+\.?\d*)/.exec(normalizeNd(name));
    return m ? parseFloat(m[1]) : null;
  }

  // Isolation prefixes (design 2.2 / wave-3 E3): special/volume entries are
  // excluded from gap detection. Checked on the RAW name (Chinese prefixes are
  // not affected by Nd normalization; `sp` is case-insensitive and must be
  // followed by whitespace/digit/separator/end so `Spare parts` is not isolated).
  const SP_PREFIX_RE = /^(?:番外|外[传傳]|特[别別]篇|sp(?=[\s\d.:：\-—]|$))/i;
  const VOLUME_PREFIX_RE = /^(?:第?\s*(?:vol(?:ume)?\.?|卷|[册冊])\s*\d+|第?\s*\d+(?:\.\d+)?\s*(?:卷|[册冊]|vol(?:ume)?))/i;
  const VOL_WITH_CH_RE = /^(?:第?\s*(?:vol(?:ume)?\.?|卷|[册冊])\s*\d+(?:\.\d+)?|第?\s*\d+(?:\.\d+)?\s*(?:卷|[册冊]|vol(?:ume)?))\s*[,:\-—/\s]*((?:(?:ch(?:apter)?\.?|ep(?:isode)?\.?|#|第)\s*\d+|\d+(?:\.\d+)?\s*(?:[话話回章]|\s*[-–—~～]\s*\d+\s*[话話回章])).*)$/i;
  const CH_RANGE_PREFIX_RE = /(?:第|ch(?:apter)?\.?|ep(?:isode)?\.?|#)\s*(\d+)\s*(?:[话話回章])?\s*[-–—~～]\s*(?:(?:第|ch(?:apter)?\.?|ep(?:isode)?\.?|#)\s*)?(\d+)(?![\d.])/i;
  const CH_RANGE_SUFFIX_RE = /(?<![\d.])(\d+)\s*[-–—~～]\s*(\d+)\s*[话話回章]/i;
  const CH_RANGE_BARE_RE = /^\s*(\d+)\s*[-–—~～]\s*(\d+)\s*$/;
  const MAX_PLAUSIBLE_EPISODE_JUMP = 5000;

  function effectiveEpisodeName(name) {
    const normalized = normalizeNd(name == null ? '' : name).trim();
    if (!normalized || SP_PREFIX_RE.test(normalized)) {
      return normalized;
    }
    const volCh = VOL_WITH_CH_RE.exec(normalized);
    return volCh ? volCh[1].trim() : normalized;
  }

  function isIsolated(name) {
    const normalized = effectiveEpisodeName(name);
    return SP_PREFIX_RE.test(normalized) || VOLUME_PREFIX_RE.test(normalized);
  }

  function parseEpisodeSpan(name) {
    const normalized = effectiveEpisodeName(name);
    if (!normalized || SP_PREFIX_RE.test(normalized) || VOLUME_PREFIX_RE.test(normalized)) {
      return null;
    }
    for (const re of [CH_RANGE_PREFIX_RE, CH_RANGE_SUFFIX_RE, CH_RANGE_BARE_RE]) {
      const m = re.exec(normalized);
      if (m) {
        const start = parseInt(m[1], 10);
        const end = parseInt(m[2], 10);
        if (
          Number.isInteger(start) &&
          Number.isInteger(end) &&
          end > start &&
          end - start <= MAX_PLAUSIBLE_EPISODE_JUMP
        ) {
          return { start, end, isInteger: true };
        }
      }
    }
    const num = parseSectionNum(normalized);
    if (num === null) {
      return null;
    }
    return { start: num, end: num, isInteger: Number.isInteger(num) };
  }

  // Classification: member (integer), bridge (decimal), isolated, unnumbered.
  // Bridge = the parsed value itself is non-integer (e.g. 10.5), matching
  // design table 2.2 where "第12话" style integers — including trailing-dot
  // forms like "12." (parse 12.0) — are members, not bridges.
  function classifyEpisode(name) {
    if (isIsolated(name)) {
      return 'isolated';
    }
    const span = parseEpisodeSpan(name);
    if (span === null) {
      return 'unnumbered';
    }
    if (!span.isInteger) {
      return 'bridge';
    }
    return 'member';
  }

  // Gap detection (design 2.3): display-order adjacent-integer scan with a
  // global present set. Direction-agnostic; prev carries across isolated/bridge
  // entries; repeated numbers never produce hints.
  function computeEpisodeGaps(episodes) {
    const names = (episodes || []).map((ep) => (ep && typeof ep === 'object' ? ep.name : ep));
    const present = new Set();
    for (const name of names) {
      const span = parseEpisodeSpan(name);
      if (!span || !span.isInteger) {
        continue;
      }
      for (let n = span.start; n <= span.end; n += 1) {
        present.add(n);
      }
    }

    const sortedPresent = Array.from(present).sort((a, b) => a - b);

    function upperBound(arr, target) {
      let lo = 0;
      let hi = arr.length;
      while (lo < hi) {
        const mid = (lo + hi) >>> 1;
        if (arr[mid] <= target) {
          lo = mid + 1;
        } else {
          hi = mid;
        }
      }
      return lo;
    }

    const gaps = [];
    let prev = null;
    names.forEach((name, index) => {
      const spanInfo = parseEpisodeSpan(name);
      if (!spanInfo || !spanInfo.isInteger) {
        return;
      }
      if (prev !== null) {
        let low = null;
        let high = null;
        if (spanInfo.start > prev.end) {
          low = prev.end;
          high = spanInfo.start;
        } else if (spanInfo.end < prev.start) {
          low = spanInfo.end;
          high = prev.start;
        }
        if (low !== null && high !== null) {
          const span = high - low;
          // Ignore calendar-date-prefixed notices (e.g. "20260101新年贺图" next to "第1话")
          // and split intervals over sortedPresent in O(|present| log |present|) without O(delta) loops.
          if (span > 1 && span <= MAX_PLAUSIBLE_EPISODE_JUMP) {
            let cursor = low + 1;
            let idx = upperBound(sortedPresent, low);
            while (idx < sortedPresent.length && sortedPresent[idx] < high) {
              const p = sortedPresent[idx];
              if (p > cursor) {
                gaps.push({ insertBeforeIndex: index, missingRuns: [cursor, p - 1] });
              }
              cursor = p + 1;
              idx += 1;
            }
            if (cursor <= high - 1) {
              gaps.push({ insertBeforeIndex: index, missingRuns: [cursor, high - 1] });
            }
          }
        }
      }
      prev = spanInfo;
    });
    return gaps;
  }

  function formatGapHint(run) {
    const [start, end] = run;
    return start === end ? `疑似缺失第 ${start} 话` : `疑似缺失第 ${start}–${end} 话`;
  }

  const episodeNumber = {
    parseSectionNum,
    classifyEpisode,
    computeEpisodeGaps,
    formatGapHint,
  };

  if (typeof window !== 'undefined') {
    window.previewUi = window.previewUi || {};
    window.previewUi.episodeNumber = episodeNumber;
  }
  if (typeof globalThis !== 'undefined') {
    globalThis.previewUiEpisodeNumber = episodeNumber;
  }
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = episodeNumber;
  }
})();
