const configuredLimit = Number(import.meta.env.VITE_MAX_UPLOAD_SIZE_MB ?? 20)
export const uploadLimitMiB = Number.isSafeInteger(configuredLimit) && configuredLimit > 0 ? configuredLimit : 20

export function githubUrl(value: string) {
  const match = /^https:\/\/github\.com(?::443)?\/([a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?)\/([a-z0-9._-]+)\/?$/i.exec(value.trim())
  const repository = match?.[2].replace(/\.git$/, '')
  if (!match || !repository || repository === '.' || repository === '..') {
    throw new Error('Enter a public HTTPS GitHub URL in the form https://github.com/owner/repository.')
  }
  return `https://github.com/${match[1]}/${repository}.git`
}

export function checkFile(file: File) {
  if (!/^.+\.(pdf|txt)$/i.test(file.name)) throw new Error('Choose a PDF or TXT file.')
  if (!file.size) throw new Error('The selected file is empty.')
  if (file.size > uploadLimitMiB * 1024 ** 2) throw new Error(`Choose a file of ${uploadLimitMiB} MiB or smaller.`)
}

export async function validateContent(file: File) {
  checkFile(file)
  if (file.name.toLowerCase().endsWith('.pdf')) {
    const header = await file.slice(0, 1024).text()
    if (!header.includes('%PDF-')) throw new Error('The selected file has no PDF header.')
    return
  }
  const bytes = new Uint8Array(await file.arrayBuffer())
  if (bytes.includes(0)) throw new Error('TXT files cannot contain null bytes.')
  try {
    new TextDecoder('utf-8', { fatal: true }).decode(bytes)
  } catch {
    throw new Error('Choose a UTF-8 encoded TXT file.')
  }
}
