'use client';
import {useWorkspaceLanguage} from './workspace-language';
import labels from '@/lib/scientific-labels.en.json';

export function useScientificLabels(){
  const {language}=useWorkspaceLanguage();
  return (key:string)=>language==='en'&&Object.hasOwn(labels,key)?labels[key as keyof typeof labels]:key;
}
