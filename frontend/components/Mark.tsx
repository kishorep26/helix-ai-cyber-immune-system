/** Five checks in a row. One of them failed. The same drawing as public/icon.svg. */
export function Mark() {
  return (
    <svg className="mark" viewBox="0 0 16 16" width="28" height="28" aria-hidden="true">
      <path d="M1 1h2v14h-2zM4 1h2v14h-2zM7 1h2v14h-2zM13 1h2v14h-2z" />
      <path className="failed" d="M10 10h2v5h-2z" />
    </svg>
  );
}
