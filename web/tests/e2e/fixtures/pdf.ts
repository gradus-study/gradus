// MIT-licensed project file (not derived from DeepTutor sources).

/** A small PDF whose pages say "TITLE, page 1", "TITLE, page 2" and so on, each with some lines under it. */
export function makePdf(title: string, pageCount: number): Buffer {
  const objects = ["<< /Type /Catalog /Pages 2 0 R >>", "", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"];
  const pages: number[] = [];
  for (let page = 1; page <= pageCount; page += 1) {
    const lines = Array.from({ length: 12 }, (_, line) => `(Line ${line + 1} of page ${page}.) Tj T*`).join(" ");
    const text = `BT /F1 24 Tf 72 720 Td 40 TL (${title}, page ${page}) Tj T* /F1 16 Tf ${lines} ET`;
    objects.push(`<< /Length ${text.length} >>\nstream\n${text}\nendstream`);
    objects.push(
      `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> ` +
        `/Contents ${objects.length} 0 R >>`,
    );
    pages.push(objects.length);
  }
  objects[1] = `<< /Type /Pages /Count ${pageCount} /Kids [${pages.map(id => `${id} 0 R`).join(" ")}] >>`;

  let file = "%PDF-1.4\n";
  const offsets = objects.map((object, index) => {
    const offset = file.length;
    file += `${index + 1} 0 obj\n${object}\nendobj\n`;
    return offset;
  });
  const table = file.length;
  file += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  file += offsets.map(offset => `${String(offset).padStart(10, "0")} 00000 n \n`).join("");
  file += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${table}\n%%EOF\n`;
  return Buffer.from(file, "latin1");
}
