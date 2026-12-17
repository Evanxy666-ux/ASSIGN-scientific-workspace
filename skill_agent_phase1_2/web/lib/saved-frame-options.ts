type SavedFrame = {
  id: string;
  mode: 'GLOBAL' | 'POCKET';
  anchor_id: string;
  inputs: Record<string, { label: string }>;
  domain_equivalence?: { frame_id: string };
};

export function savedFrameOptions(frames: SavedFrame[]) {
  const shortCounts = new Map<string, number>();
  const memberCounts = new Map<string, number>();

  const options = frames.flatMap(frame => {
    const anchor = frame.inputs[frame.anchor_id]?.label ?? '';
    const partners = Object.entries(frame.inputs)
      .filter(([id]) => id !== frame.anchor_id)
      .map(([, pose]) => pose.label)
      .sort();
    const members = [anchor, ...partners].join(' / ');
    const modes = frame.domain_equivalence ? [frame.mode, 'DOMAIN'] : [frame.mode];

    return modes.map(mode => {
      const short = `${anchor} · ${mode}`;
      const detailed = `${members} · ${mode}`;
      shortCounts.set(short, (shortCounts.get(short) ?? 0) + 1);
      memberCounts.set(detailed, (memberCounts.get(detailed) ?? 0) + 1);
      return { frameId: frame.id, value: `${frame.id}|${mode}`, short, detailed };
    });
  });

  return options.map(({ frameId, value, short, detailed }) => {
    if (shortCounts.get(short) === 1) return { value, label: short };
    if (memberCounts.get(detailed) === 1) return { value, label: detailed };
    return { value, label: `${detailed} · ${frameId}` };
  });
}
