/** The footnote mark: the sign that an answer points at its sources. Decorative. */
export function Mark({ className = 'mark' }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 32 32" aria-hidden="true" focusable="false">
      <circle cx="16" cy="16" r="16" className="mark__disc" />
      <g className="mark__rays" strokeWidth="3.4" strokeLinecap="round">
        <line x1="16" y1="7" x2="16" y2="25" />
        <line x1="8.2" y1="11.5" x2="23.8" y2="20.5" />
        <line x1="8.2" y1="20.5" x2="23.8" y2="11.5" />
      </g>
    </svg>
  );
}
