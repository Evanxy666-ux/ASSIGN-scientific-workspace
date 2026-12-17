import {redirect} from 'next/navigation';

export type LegacyProps = {searchParams:Promise<Record<string,string|string[]|undefined>>};

export async function legacyRoute(props:LegacyProps, destination:string, defaultTab?:string) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(await props.searchParams)) {
    for (const item of Array.isArray(value) ? value : value === undefined ? [] : [value]) query.append(key,item);
  }
  if (defaultTab && !query.has('bpTab')) query.set('bpTab',defaultTab);
  redirect(destination + (query.size ? '?' + query.toString() : ''));
}
