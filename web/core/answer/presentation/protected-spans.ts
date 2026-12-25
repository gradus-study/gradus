// MIT-licensed project file (not derived from DeepTutor sources).
export function protectedSpans(content: string) {
  const spans: [string, string][] = []
  let marker = '\uE000'
  while (content.includes(marker)) marker += '\uE000'
  return {
    mask(value: string): string {
      const index = spans.length
        .toString(16)
        .replace(/./g, digit => String.fromCharCode(0xe010 + parseInt(digit, 16)))
      const key = `${marker}${index}\uE001`
      spans.push([key, value])
      return key
    },
    restore(value: string): string {
      return spans.reduceRight(
        (text, [key, original]) => text.replaceAll(key, () => original),
        value
      )
    },
  }
}
