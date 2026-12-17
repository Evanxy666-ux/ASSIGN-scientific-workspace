import type {Metadata} from 'next';
import {Suspense,type ReactNode} from 'react';
import {RouteContextObserver} from '../components/local-science/research-context';
import {FigureLightbox} from '../components/local-science/figure-lightbox';
import './globals.css';
import './showcase.css';
import './research.css';
import './local-science.css';
import './syncraft.css';
import '../components/local-science/evidence-workspace.css';

export const metadata:Metadata={title:'ASSIGN Scientific Workspace',description:'Local scientific research workspace'};
export default function RootLayout({children}:{children:ReactNode}) {
  return <html lang="zh-CN"><body>{children}<FigureLightbox/><Suspense fallback={null}><RouteContextObserver/></Suspense></body></html>;
}
