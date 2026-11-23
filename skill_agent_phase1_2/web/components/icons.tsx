import type { CSSProperties } from 'react';
const paths: Record<string,string> = {
  dashboard:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  replay:'M3 11a9 9 0 1 1 2.5 7 M3 4v7h7 M10 8l6 4-6 4z',
  molecule:'M8 3l8 0 4 7-4 7H8l-4-7z M8 3l-2-2 M20 10h3 M8 17l-3 5 M16 17l3 5',
  table:'M3 4h18v16H3z M3 10h18 M9 4v16 M3 15h18',
  workflow:'M3 3h6v6H3z M15 15h6v6h-6z M15 3h6v6h-6z M9 6h6 M6 9v9h9',
  report:'M5 2h10l4 4v16H5z M14 2v5h5 M9 11h6 M9 15h6 M9 19h4',
  arrow:'M4 12h16 M14 6l6 6-6 6',check:'M5 12l4 4L20 5',lock:'M6 10h12v11H6z M9 10V6a3 3 0 0 1 6 0v4',
  search:'M10.5 18a7.5 7.5 0 1 0 0-15 7.5 7.5 0 0 0 0 15 M16 16l5 5',
  download:'M12 3v12 M7 10l5 5 5-5 M4 17v4h16v-4',info:'M12 16v-5 M12 7v.1 M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0',
  chevron:'M9 5l7 7-7 7',file:'M5 2h10l4 4v16H5z M14 2v5h5',external:'M14 3h7v7 M21 3L10 14 M10 3H3v18h18v-7',
};
export function Icon({name,size=20,style}:{name:string;size?:number;style?:CSSProperties}) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" style={style}><path d={paths[name] ?? paths.info}/></svg>;
}
