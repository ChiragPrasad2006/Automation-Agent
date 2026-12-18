import type { SVGProps } from 'react'

type IconProps = SVGProps<SVGSVGElement> & { size?: number }

function IconBase({ size = 16, children, ...props }: IconProps): JSX.Element {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      {children}
    </svg>
  )
}

export function BrandMark(props: IconProps): JSX.Element {
  return (
    <IconBase size={18} {...props}>
      <rect x="2.5" y="2.5" width="11" height="11" rx="2.5" />
      <path d="M5.5 8h5M8 5.5v5" />
    </IconBase>
  )
}

export function ChatIcon(props: IconProps): JSX.Element {
  return (
    <IconBase {...props}>
      <path d="M3 3.5h10a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1H6.5L3.5 14v-2.5H3a1 1 0 0 1-1-1v-6a1 1 0 0 1 1-1Z" />
    </IconBase>
  )
}

export function ModelsIcon(props: IconProps): JSX.Element {
  return (
    <IconBase {...props}>
      <rect x="2.5" y="2.5" width="11" height="4.5" rx="1" />
      <rect x="2.5" y="9" width="11" height="4.5" rx="1" />
      <path d="M5 4.75h.01M5 11.25h.01" />
    </IconBase>
  )
}

export function SkillsIcon(props: IconProps): JSX.Element {
  return (
    <IconBase {...props}>
      <path d="M5 2.5h6v4L8 8.5 5 6.5v-4Z" />
      <path d="M3 10.5h10M4.5 13.5h7" />
    </IconBase>
  )
}

export function McpIcon(props: IconProps): JSX.Element {
  return (
    <IconBase {...props}>
      <circle cx="4" cy="4" r="1.5" />
      <circle cx="12" cy="4" r="1.5" />
      <circle cx="8" cy="12" r="1.5" />
      <path d="M5.3 4.8 7.2 10.6M10.7 4.8 8.8 10.6M5.5 4h5" />
    </IconBase>
  )
}

export function AutomationsIcon(props: IconProps): JSX.Element {
  return (
    <IconBase {...props}>
      <circle cx="8" cy="8" r="5.5" />
      <path d="M8 5v3.2l2.2 1.3" />
    </IconBase>
  )
}

export function SettingsIcon(props: IconProps): JSX.Element {
  return (
    <IconBase {...props}>
      <path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11" />
      <circle cx="5.5" cy="4.5" r="1.25" fill="var(--bg-elev)" />
      <circle cx="10.5" cy="8" r="1.25" fill="var(--bg-elev)" />
      <circle cx="6.5" cy="11.5" r="1.25" fill="var(--bg-elev)" />
    </IconBase>
  )
}

export function PlusIcon(props: IconProps): JSX.Element {
  return (
    <IconBase {...props}>
      <path d="M8 3.5v9M3.5 8h9" />
    </IconBase>
  )
}

export function RefreshIcon(props: IconProps): JSX.Element {
  return (
    <IconBase {...props}>
      <path d="M13 4.5A5.5 5.5 0 0 0 3.7 5.3M3 3v2.5h2.5" />
      <path d="M3 11.5a5.5 5.5 0 0 0 9.3-.8M13 13v-2.5h-2.5" />
    </IconBase>
  )
}

export function CloseIcon(props: IconProps): JSX.Element {
  return (
    <IconBase {...props}>
      <path d="M4.5 4.5 11.5 11.5M11.5 4.5 4.5 11.5" />
    </IconBase>
  )
}

export function ChevronIcon({ open, ...props }: IconProps & { open?: boolean }): JSX.Element {
  return (
    <IconBase {...props}>
      {open ? <path d="m4 6 4 4 4-4" /> : <path d="m6 4 4 4-4 4" />}
    </IconBase>
  )
}

export function AlertIcon(props: IconProps): JSX.Element {
  return (
    <IconBase {...props}>
      <circle cx="8" cy="8" r="5.5" />
      <path d="M8 5.2v3.3M8 10.8h.01" />
    </IconBase>
  )
}

export function ArrowRightIcon(props: IconProps): JSX.Element {
  return (
    <IconBase strokeWidth={1.85} {...props}>
      <path d="M3.5 8h9" />
      <path d="m8.75 4.25 3.75 3.75-3.75 3.75" />
    </IconBase>
  )
}

export function StopSquareIcon(props: IconProps): JSX.Element {
  return (
    <IconBase {...props}>
      <rect x="5" y="5" width="6" height="6" rx="1.2" fill="currentColor" stroke="none" />
    </IconBase>
  )
}
