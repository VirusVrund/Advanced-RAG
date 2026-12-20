import { Menu } from '@base-ui/react/menu'
import type { ReactNode } from 'react'

interface Action {
  label: string
  disabled?: boolean
  run: () => void
}

export function ActionsMenu({ label, trigger, actions }: { label: string; trigger: ReactNode; actions: Action[] }) {
  return <Menu.Root>
    <Menu.Trigger aria-label={label} className="inline-flex min-h-9 items-center gap-2 rounded-md px-2 hover:bg-secondary">
      {trigger}
    </Menu.Trigger>
    <Menu.Portal><Menu.Positioner align="end" sideOffset={5} className="z-20">
      <Menu.Popup className="min-w-40 rounded-lg border bg-popover p-1 text-sm shadow-lg">
        {actions.map(action => <Menu.Item key={action.label} disabled={action.disabled} onClick={action.run}
          className="cursor-pointer rounded px-3 py-2 outline-none data-highlighted:bg-secondary data-disabled:opacity-50">
          {action.label}
        </Menu.Item>)}
      </Menu.Popup>
    </Menu.Positioner></Menu.Portal>
  </Menu.Root>
}
