/** Small line icons. Decorative: the words beside them say what they mean. */
const PATHS = {
  ask: 'M4 5.5A1.5 1.5 0 0 1 5.5 4h13A1.5 1.5 0 0 1 20 5.5v9a1.5 1.5 0 0 1-1.5 1.5H10l-4.5 4v-4h0A1.5 1.5 0 0 1 4 14.5z',
  history: 'M12 7v5l3 2M4.5 12a7.5 7.5 0 1 0 2.2-5.3M4 4.5v3.5h3.5',
  library: 'M5 4.5h4v15H5zM9 4.5h4v15H9zM14.2 6l3.8-1 3 13.6-3.8 1z',
  schedule: 'M4 6.5h8M8.5 12H19M6 17.5h7.5',
  account: 'M12 12.5a4 4 0 100-8 4 4 0 000 8zM4.5 20c.6-3.4 3.6-5.5 7.5-5.5s6.9 2.1 7.5 5.5',
  admin: 'M12 3.5l7 2.5v5.5c0 4.2-2.9 7.4-7 9-4.1-1.6-7-4.8-7-9V6zM9.2 12l2 2 3.8-4',
  plus: 'M12 5v14M5 12h14',
  out: 'M10 4.5H6.5A1.5 1.5 0 0 0 5 6v12a1.5 1.5 0 0 0 1.5 1.5H10M14 8l4 4-4 4M18 12H9.5',
  check: 'M5 12.5l4.5 4.5L19 7.5',
  arrow: 'M5 12h14M13 6l6 6-6 6',
  info: 'M12 20.5a8.5 8.5 0 1 0 0-17 8.5 8.5 0 0 0 0 17zM12 11v5.500M12 7.800v.2',
  mail: 'M4.5 6.5h15v11h-15zM4.5 7l7.5 6 7.5-6',
  lock: 'M7 11V8a5 5 0 0 1 10 0v3M5.5 11h13v8.5h-13zM12 14.5v2',
  mic: 'M12 4a2.500 2.500 0 0 0-2.500 2.500v5a2.500 2.500 0 0 0 5 0v-5A2.500 2.500 0 0 0 12 4zM6.500 11.500a5.500 5.500 0 0 0 11 0M12 17v3M9 20h6',
  stop: 'M7.500 7.500h9v9h-9z',
  eye: 'M2.5 12s3.5-6.5 9.5-6.5S21.500 12 21.500 12s-3.5 6.5-9.5 6.500S2.500 12 2.500 12zM12 14.800a2.800 2.800 0 1 0 0-5.600 2.800 2.800 0 0 0 0 5.600z',
  eyeOff: 'M4 4l16 16M9.900 5.800A9 9 0 0 1 12 5.500c6 0 9.500 6.500 9.500 6.500a15 15 0 0 1-2.700 3.400M6.300 7.700A15 15 0 0 0 2.500 12s3.500 6.500 9.500 6.500a9 9 0 0 0 3.600-.8M9.900 10a2.800 2.800 0 0 0 4 4',
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name }: { name: IconName }) {
  return (
    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path d={PATHS[name]} />
    </svg>
  );
}
