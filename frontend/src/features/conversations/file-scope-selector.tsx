import { useMemo } from 'react'
import { Combobox } from '@base-ui/react/combobox'
import { Check, ChevronDown, FileText, Folder, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { IndexedFile } from '@/features/projects/api'

type Option = { path: string | null; label: string; language?: string | null }
type Group = { category: string | null; items: Option[] }
const repository: Option = { path: null, label: 'Entire Repository' }

export function FileScopeSelector({ files, value, onChange, loading, error, retry }: {
  files?: IndexedFile[]; value: string | null; onChange: (path: string | null) => void
  loading: boolean; error: Error | null; retry: () => void
}) {
  const groups = useMemo(() => {
    const categories = new Map<string, Option[]>()
    for (const file of files ?? []) {
      const category = file.file_category || 'Other files'
      const items = categories.get(category) ?? []
      items.push({ path: file.file_path, label: file.file_path, language: file.language })
      categories.set(category, items)
    }
    return [
      { category: null, items: [repository] },
      ...Array.from(categories.keys()).sort().map(category => ({ category, items: categories.get(category)! })),
    ]
  }, [files])
  const selected: Option = value === null ? repository : { path: value, label: value }
  return <div className="min-w-0 space-y-1">
    <div className="flex min-w-0 items-center gap-2">
      <span className="shrink-0 text-xs text-muted-foreground">Search scope</span>
      <Combobox.Root<Option> items={groups} value={selected}
        isItemEqualToValue={(a, b) => a.path === b.path} itemToStringLabel={item => item.label}
        onValueChange={item => onChange(item?.path ?? null)} autoHighlight>
        <Combobox.Trigger render={<Button type="button" variant="outline" size="sm" />}
          aria-label={`Search scope: ${selected.label}`} title={selected.label} className="min-w-0 shrink">
          {value === null ? <Folder /> : <FileText />}
          <span className="truncate">{selected.label}</span><ChevronDown />
        </Combobox.Trigger>
        <Combobox.Portal>
          <Combobox.Positioner side="top" align="start" sideOffset={6} className="z-50 max-w-[calc(100vw-1rem)]">
            <Combobox.Popup className="flex max-h-(--available-height) w-[min(28rem,calc(100vw-1rem))] flex-col overflow-hidden rounded-lg border bg-card p-2 text-foreground shadow-lg">
              <Combobox.Input aria-label="Search indexed files" placeholder="Search filename or path…"
                className="w-full rounded-md border bg-background px-3 py-2 text-sm focus-visible:outline-primary" />
              <Combobox.Empty className="text-sm text-muted-foreground">No matching files.</Combobox.Empty>
              <Combobox.List className="mt-1 min-h-0 max-h-64 overflow-y-auto overscroll-contain">
                {(group: Group) => <Combobox.Group key={group.category ?? ''} items={group.items}>
                  {group.category && <Combobox.GroupLabel className="px-2 pt-2 text-xs font-medium text-muted-foreground capitalize">
                    {group.category.replaceAll('_', ' ')}
                  </Combobox.GroupLabel>}
                  <Combobox.Collection>{(item: Option) =>
                    <Combobox.Item key={item.path ?? ''} value={item}
                      className="flex cursor-pointer items-start gap-2 rounded px-2 py-1.5 text-sm data-highlighted:bg-secondary">
                      {item.path === null ? <Folder size={15} /> : <FileText size={15} className="shrink-0" />}
                      <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">{item.label}</span>
                      {item.language && <span className="text-xs text-muted-foreground">{item.language}</span>}
                      <Combobox.ItemIndicator><Check size={14} /></Combobox.ItemIndicator>
                    </Combobox.Item>}
                  </Combobox.Collection>
                </Combobox.Group>}
              </Combobox.List>
            </Combobox.Popup>
          </Combobox.Positioner>
        </Combobox.Portal>
      </Combobox.Root>
      {value !== null && <Button type="button" variant="ghost" size="icon-xs" aria-label="Clear file scope" title="Search entire repository"
        onClick={() => onChange(null)}><X /></Button>}
    </div>
    {value !== null && <p className="text-xs text-muted-foreground">Questions search only the selected file.</p>}
    {loading && <p role="status" className="text-xs text-muted-foreground">Loading indexed files…</p>}
    {error ? <div role="alert" className="text-xs text-muted-foreground">Could not load indexed files. {error.message}
      <Button type="button" size="xs" variant="link" onClick={retry}>Retry file list</Button>
    </div> : files?.length === 0 && <p className="text-xs text-muted-foreground">No indexed files available.</p>}
  </div>
}
