import { useId } from "react";

/** SnipOps mark: a ribbon curve sheared by a diagonal snip notch. */
export function SnipOpsMark({ size = 28, className }: { size?: number; className?: string }) {
  const id = useId().replace(/:/g, "");
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" fill="none" aria-hidden="true" className={className}>
      <defs>
        <linearGradient id={`g${id}`} x1="2" y1="28" x2="30" y2="4" gradientUnits="userSpaceOnUse">
          <stop stopColor="#E07A7F" />
          <stop offset=".55" stopColor="#F0B49C" />
          <stop offset="1" stopColor="#C9A24A" />
        </linearGradient>
        <mask id={`m${id}`}>
          <rect width="32" height="32" fill="#fff" />
          <path d="M12 2 L20 30" stroke="#000" strokeWidth="3" />
        </mask>
      </defs>
      <path d="M3 25C9 3 16 29 29 7" stroke={`url(#g${id})`} strokeWidth="6" strokeLinecap="round" mask={`url(#m${id})`} />
      <path d="M13.4 16.2 17.9 17.9 15.6 21.7Z" fill="currentColor" />
    </svg>
  );
}

export function Wordmark({ className = "" }: { className?: string }) {
  return (
    <span className={`mk-wordmark ${className}`}>
      <SnipOpsMark size={26} />
      <span>SnipOps</span>
    </span>
  );
}
