// A receipt file, made ready for the server before it is uploaded. The
// server takes one file of at most 5 MB, and only PNG, JPEG, WebP, GIF or
// PDF; a phone camera's full-size photo passes that size, and a HEIC is not
// on the list. The phone app re-encodes a photo before sending it
// (mobile/src/lib/pure.ts, RECEIPT_PHOTO_QUALITY); every web receipt door
// hands its file to prepareReceiptFile() for the same reason. The decisions
// are kept free of the DOM so a plain-node test can exercise them; only
// prepareReceiptFile() touches a canvas.

/** The server's ceiling on one receipt or check file, photo or PDF. */
export const RECEIPT_MAX_BYTES = 5 * 1024 * 1024;

/** A photo larger than this is shrunk even though the server would still
 *  take it: it leaves room under the ceiling and spares the upload. */
export const RECEIPT_SHRINK_OVER = 4 * 1024 * 1024;

/** The long edge of a shrunk photo, in pixels. A receipt is print on
 *  paper, which stays legible well below a camera's full resolution, and
 *  the server reads its own optimized copy. */
export const RECEIPT_MAX_EDGE = 2500;

/** The JPEG qualities tried in turn until the copy fits the ceiling. The
 *  first is the quality the phone's pickers re-encode at. */
export const RECEIPT_QUALITY_STEPS = [0.5, 0.35, 0.2] as const;

const SERVER_IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp",
                            "image/gif"];
const IMAGE_EXTENSIONS: Record<string, string> = {
  png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg",
  webp: "image/webp", gif: "image/gif", heic: "image/heic",
  heif: "image/heif" };

export type ReceiptFileFacts = { name: string; type: string; size: number };
export type ReceiptPlan = "send" | "shrink" | { refuse: string };

/** The type a picked file is, from what the browser reports — or, where
 *  it reports nothing (a HEIC outside Safari often has no type), from the
 *  file's extension. */
function receiptFileType(f: { name: string; type: string }): string {
  const type = (f.type || "").toLowerCase();
  if (type) return type;
  const ext = /\.([a-z0-9]+)$/i.exec(f.name || "")?.[1]?.toLowerCase() ?? "";
  return ext === "pdf" ? "application/pdf" : IMAGE_EXTENSIONS[ext] ?? "";
}

/** What is said, before uploading, about a file larger than the server
 *  takes — the phone's sentence (receiptTooLarge in its pure.ts). */
const TOO_LARGE = "This file is over the 5 MB a receipt can be. Photograph "
  + "just the receipt, closer up, or pick a smaller copy.";

/** What to do with a picked receipt file: send it as it is, shrink it
 *  first, or tell the person why it cannot go.
 *  - a PDF cannot be shrunk here, so one over the ceiling is refused with
 *    a sentence and one under it is sent;
 *  - an image of a type the server takes, at a size that leaves room
 *    under the ceiling, is sent untouched;
 *  - any other image — larger, or of a type the server refuses — is
 *    re-encoded;
 *  - anything else is the server's to judge. */
export function receiptUploadPlan(f: ReceiptFileFacts): ReceiptPlan {
  const type = receiptFileType(f);
  if (type === "application/pdf")
    return f.size > RECEIPT_MAX_BYTES ? { refuse: TOO_LARGE } : "send";
  if (!type.startsWith("image/")) return "send";
  if (SERVER_IMAGE_TYPES.includes(type) && f.size <= RECEIPT_SHRINK_OVER)
    return "send";
  return "shrink";
}

/** What to do with a photo that was to be shrunk but that this browser
 *  cannot open: one the server takes as it is still goes; one it would
 *  refuse is explained to the person instead of uploaded. */
export function receiptUndecodable(f: ReceiptFileFacts)
    : "send" | { refuse: string } {
  if (!SERVER_IMAGE_TYPES.includes(receiptFileType(f)))
    return { refuse: "This browser can't open this kind of photo, so it "
      + "can't be made into one a receipt can be. Pick a JPEG or PNG "
      + "copy, or take a screenshot of the photo and attach that." };
  return f.size > RECEIPT_MAX_BYTES ? { refuse: TOO_LARGE } : "send";
}

/** A photo's size with its long edge capped at `maxEdge`, shape kept. A
 *  photo already within the cap keeps its size — never enlarged. */
export function receiptScaledSize(width: number, height: number,
                                  maxEdge: number = RECEIPT_MAX_EDGE)
    : { width: number; height: number } {
  const long = Math.max(width, height);
  if (!(long > maxEdge)) return { width, height };
  const k = maxEdge / long;
  return { width: Math.max(1, Math.round(width * k)),
           height: Math.max(1, Math.round(height * k)) };
}

/** The name of the shrunk copy — always a JPEG, whatever was picked. */
export function shrunkReceiptName(name: string): string {
  const stem = (name || "").replace(/\.[a-z0-9]+$/i, "");
  return `${stem || "receipt"}.jpg`;
}

/** A photo opened the way up its camera recorded: a phone stores a
 *  portrait shot on its side with a note saying which way is up, and a
 *  copy drawn without reading the note comes out sideways. A browser
 *  that does not take the option opens the photo its own way. */
async function uprightBitmap(file: File): Promise<ImageBitmap> {
  try {
    return await createImageBitmap(file, { imageOrientation: "from-image" });
  } catch {
    return await createImageBitmap(file);
  }
}

/** The file to upload for a picked receipt: the file itself when the
 *  server takes it, or a smaller JPEG copy drawn through a canvas. Throws
 *  an Error whose message is a sentence for the person when the file
 *  cannot be made into one the server takes — nothing is uploaded then. */
export async function prepareReceiptFile(file: File): Promise<File> {
  const plan = receiptUploadPlan(file);
  if (plan === "send") return file;
  if (plan !== "shrink") throw new Error(plan.refuse);
  let photo: ImageBitmap;
  try {
    photo = await uprightBitmap(file);
  } catch {
    const fallback = receiptUndecodable(file);
    if (fallback === "send") return file;
    throw new Error(fallback.refuse);
  }
  try {
    const { width, height } = receiptScaledSize(photo.width, photo.height);
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("no canvas");
    // a JPEG has no transparency: see-through areas become paper white
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, width, height);
    ctx.drawImage(photo, 0, 0, width, height);
    for (const quality of RECEIPT_QUALITY_STEPS) {
      const blob = await new Promise<Blob | null>((done) =>
        canvas.toBlob(done, "image/jpeg", quality));
      if (blob && blob.type === "image/jpeg"
          && blob.size <= RECEIPT_MAX_BYTES)
        return new File([blob], shrunkReceiptName(file.name),
                        { type: "image/jpeg" });
    }
  } catch { /* the canvas could not produce a copy — judged below */ }
  finally {
    photo.close();
  }
  const fallback = receiptUndecodable(file);
  if (fallback === "send") return file;
  throw new Error(fallback.refuse);
}
