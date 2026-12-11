export async function shareCompanionFile(file: File) {
  if (navigator.canShare?.({ files: [file] })) {
    try {
      await navigator.share({ files: [file] })
      return { filename: file.name }
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return null
      // Safari may expire the gesture while a saved result is loading.
    }
  }
  const url = URL.createObjectURL(file)
  const link = document.createElement('a')
  link.href = url
  link.download = file.name
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 30_000)
  return { filename: file.name }
}

export function shareCompanionMarkdown(name: string, markdown: string) {
  const filename = (name || 'Subtext').replace(/[/:\\<>|?*\u0000-\u001f]/g, '-').slice(0, 110)
  return shareCompanionFile(new File([markdown], filename.endsWith('.md') ? filename : filename + '.md', {
    type: 'text/markdown;charset=utf-8',
  }))
}

export const markdownQuote = (quote: string) => quote.split('\n').map(line => `> ${line}`).join('\n')
