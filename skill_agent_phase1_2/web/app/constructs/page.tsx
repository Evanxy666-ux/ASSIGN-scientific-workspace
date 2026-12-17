import {legacyRoute, type LegacyProps} from '@/lib/legacy-route';

export default function Page(props:LegacyProps) {
  return legacyRoute(props, '/binding-predictions', 'structure');
}
