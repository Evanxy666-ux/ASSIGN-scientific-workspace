'use client';
import {useWorkspaceLanguage} from './workspace-language';
import {PageHeader} from './ui';

export function FrozenPreviewEmpty() {
  const english = useWorkspaceLanguage().language === 'en';
  return <section data-testid="frozen-preview-empty"><PageHeader
    title={english ? 'Historical evidence preview' : '历史证据预览'}
    description={english ? 'This installation has no frozen research snapshot for this preview.' : '此预览没有载入历史研究快照。'}/>
  </section>;
}
