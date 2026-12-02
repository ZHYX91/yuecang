import { readFile, readdir, writeFile } from 'node:fs/promises';

const frontend = new URL('../', import.meta.url);
const lock = JSON.parse(await readFile(new URL('package-lock.json', frontend), 'utf8'));
const notices = [];

for (const [directory, dependency] of Object.entries(lock.packages)) {
  // Vite also contributes the production module preload runtime.
  if (!directory || (dependency.dev && directory !== 'node_modules/vite')) continue;
  const packageDirectory = new URL(`${directory}/`, frontend);
  const licenseFiles = (await readdir(packageDirectory))
    .filter((name) => /^(licen[cs]e|copying|notice)(\.|$)/i.test(name))
    .sort();
  if (!licenseFiles.length)
    throw new Error(`Missing browser distribution license for ${directory}`);

  const manifest = JSON.parse(await readFile(new URL('package.json', packageDirectory), 'utf8'));
  if (manifest.version !== dependency.version) {
    throw new Error(`Run npm ci before building: ${manifest.name} differs from package-lock.json`);
  }
  for (const name of licenseFiles) {
    const license = await readFile(new URL(name, packageDirectory), 'utf8');
    notices.push(`${manifest.name}@${manifest.version} (${name})\n\n${license.trimEnd()}`);
  }
}

await writeFile(
  new URL('../src/yuecang/web/dist/THIRD-PARTY-NOTICES.txt', frontend),
  `${notices.join('\n\n')}\n`,
);
