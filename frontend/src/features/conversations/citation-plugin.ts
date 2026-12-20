import type { Element, Root, Text } from 'hast'

// Work on Markdown text nodes so code, link labels, and link destinations stay intact.
export function citationPlugin(references: ReadonlySet<string>) {
  function walk(parent: Root | Element) {
    const children: typeof parent.children = []
    for (const child of parent.children) {
      if (child.type === 'doctype') continue
      if (child.type === 'element' && !['pre', 'code', 'a'].includes(child.tagName)) walk(child)
      if (child.type !== 'text') {
        children.push(child)
        continue
      }
      let offset = 0
      for (const match of child.value.matchAll(/\[(S[1-9]\d*)\]/g)) {
        if (!references.has(match[1])) continue
        const index = match.index
        if (index > offset) children.push({ type: 'text', value: child.value.slice(offset, index) })
        const label: Text = { type: 'text', value: match[0] }
        children.push({ type: 'element', tagName: 'button', properties: { dataReference: match[1] }, children: [label] })
        offset = index + match[0].length
      }
      if (!offset) children.push(child)
      else if (offset < child.value.length) children.push({ type: 'text', value: child.value.slice(offset) })
    }
    parent.children = children
  }
  return () => (tree: Root) => walk(tree)
}
