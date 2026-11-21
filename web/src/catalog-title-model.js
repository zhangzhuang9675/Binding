const LATIN_LETTER = /\p{Script=Latin}/u;
const LETTER = /\p{L}/u;
const PUNCTUATION_OR_SYMBOL = /[\p{P}\p{S}]/u;
const TITLE_SEPARATOR = /[丨｜]/u;
const MEDIA_TAG = /(?:2160p|1080p|720p|4k|8k|web[-_. ]?dl|bluray|blu-ray|h\.?264|h\.?265|x\.?264|x\.?265|10bit|hdr|aac|mkv|mp4)/giu;

function hasNonLatinLetter(value) {
  return Array.from(value).some(character => LETTER.test(character) && !LATIN_LETTER.test(character));
}

/** Suggest a display-only work title from a default directory title. */
export function autoFormalTitle(value) {
  if (typeof value !== "string") return "";
  const source = value.normalize("NFKC").replace(MEDIA_TAG, " ").trim();
  if (!source || !hasNonLatinLetter(source)) return source;
  const tokens = source.split(/\s+/u).map(token => {
    const containsNonLatinLetter = hasNonLatinLetter(token);
    const containsLatinLetter = Array.from(token).some(character => LATIN_LETTER.test(character));
    if (!containsNonLatinLetter && containsLatinLetter) return "";
    return Array.from(token)
      .filter(character => !LATIN_LETTER.test(character) && !PUNCTUATION_OR_SYMBOL.test(character)
        && !TITLE_SEPARATOR.test(character))
      .join("");
  }).filter(Boolean);
  return tokens.join(" ").trim() || source;
}
