// Takes the logo that each publisher of src/lib/hub-avatar-owners.ts has on Hugging Face today and writes
//   public/model-logos/huggingface/<owner>.webp  what the screens show, 96 px
//   scripts/hub-logos.json                       the page and the picture each one came from
// Run `node scripts/update-hub-logos.mjs` to renew all of them, or name some: `... qwen zai-org`.
// To add a publisher, put it in hub-avatar-owners.ts first, in lower case.
// This is the only place that calls Hugging Face: the portal runs without the internet and serves the files.
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";

const SIZE = 96;
const RECORD = new URL("./hub-logos.json", import.meta.url);
const LOGOS = new URL("../public/model-logos/huggingface/", import.meta.url);

/** The card the logos lie on in the dark theme, as relative luminance. White is 1. */
const DARK_CARD = 0.009;
const TILE = { light: "#ffffff", dark: "#18181b" };

/** Logos that are a round plate on white: the radius in px that cuts the white corners off, which the dark theme would show. */
const PLATES = { autotrust: 12, moonshotai: 27 };

const linear = (value) => (value <= 10.31 ? value / 3294.6 : ((value / 255 + 0.055) / 1.055) ** 2.4);
const contrast = (a, b) => (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);

/**
 * The tile that a logo needs behind it, from its RGBA pixels: a dark mark on nothing disappears in the dark
 * theme and a white one in the light theme. A logo that fills most of its square brings its own background.
 */
export function tileFor(pixels) {
  const marks = [];
  for (let at = 0; at < pixels.length; at += 4) {
    if (pixels[at + 3] < 128) continue;
    marks.push(0.2126 * linear(pixels[at]) + 0.7152 * linear(pixels[at + 1]) + 0.0722 * linear(pixels[at + 2]));
  }
  if (marks.length > pixels.length / 4 * 0.7) return null;
  const standsOut = (card) => marks.filter((mark) => contrast(mark, card) >= 2).length / marks.length;
  if (standsOut(DARK_CARD) < 0.8) return TILE.light;
  return standsOut(1) < 0.02 ? TILE.dark : null;
}

async function drawn(owner, picture) {
  const { default: sharp } = await import("sharp");
  const clear = { r: 0, g: 0, b: 0, alpha: 0 };
  const tile = tileFor(await sharp(picture).ensureAlpha().resize(64, 64, { fit: "contain", background: clear }).raw().toBuffer());
  const plate = `<svg width="${SIZE}" height="${SIZE}"><rect width="${SIZE}" height="${SIZE}" rx="${PLATES[owner] ?? 0}"/></svg>`;
  const logo = tile
    ? sharp(await sharp(picture).trim().resize(SIZE - 20, SIZE - 20, { fit: "contain", background: clear }).png().toBuffer())
      .extend({ top: 10, bottom: 10, left: 10, right: 10, background: clear }).flatten({ background: tile })
    : sharp(picture).ensureAlpha().resize(SIZE, SIZE, { fit: "contain", background: clear }).composite([{ input: Buffer.from(plate), blend: "dest-in" }]);
  return { tile, file: await logo.webp({ quality: 90 }).toBuffer() };
}

async function get(address) {
  const answer = await fetch(address);
  if (answer.status === 429) throw new Error(`Hugging Face asks to wait ${answer.headers.get("retry-after")} seconds`);
  return answer.ok ? answer : null;
}

async function update(owner) {
  const answer = await get(`https://huggingface.co/api/organizations/${owner}/overview`) ?? await get(`https://huggingface.co/api/users/${owner}/overview`);
  const profile = await answer?.json();
  // A publisher that never set a picture gets a generated pattern, which is not a logo.
  if (!profile?.avatarUrl?.startsWith("https://")) throw new Error(`${owner} has no logo on Hugging Face`);
  const picture = await get(profile.avatarUrl);
  if (!picture) throw new Error(`${owner}: ${profile.avatarUrl} does not load`);
  const { tile, file } = await drawn(owner, Buffer.from(await picture.arrayBuffer()));
  await writeFile(new URL(`${owner}.webp`, LOGOS), file);
  return {
    name: profile.fullname, page: `https://huggingface.co/${profile.name ?? profile.user}`, verified: profile.isVerified ?? false,
    picture: profile.avatarUrl, ...(tile && { tile }), checked: new Date().toISOString().slice(0, 10),
  };
}

async function main(named) {
  const { hubAvatarOwners } = await import("../src/lib/hub-avatar-owners.ts");
  const owners = named.length ? named.map((owner) => owner.toLowerCase()) : [...hubAvatarOwners];
  const record = JSON.parse(await readFile(RECORD, "utf8").catch(() => "{}"));
  await mkdir(LOGOS, { recursive: true });
  const problems = [];
  for (let at = 0; at < owners.length; at += 8) {
    await Promise.all(owners.slice(at, at + 8).map(async (owner) => {
      try { record[owner] = await update(owner); } catch (error) { problems.push(error.message); }
    }));
  }
  const kept = Object.keys(record).filter((owner) => hubAvatarOwners.has(owner)).sort();
  await writeFile(RECORD, `${JSON.stringify(Object.fromEntries(kept.map((owner) => [owner, record[owner]])), null, 2)}\n`);
  console.log(`${owners.length - problems.length} of ${owners.length} logos written`);
  if (problems.length) { console.error(problems.join("\n")); process.exitCode = 1; }
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) await main(process.argv.slice(2));
