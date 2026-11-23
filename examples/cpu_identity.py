"""Calculate a real identity, descriptor set and 2D drawing for ethanol on CPU."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from skill_agent_phase1_2.scientific.rdkit_properties import calculate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path, help='A new output directory')
    args = parser.parse_args()
    result = calculate({'id':'DEMO-ETHANOL','smiles':'CCO','expected_inchikey':'LFQSCWFLJHTTHZ-UHFFFAOYSA-N'})
    if result['identity']['stereo_status'] != 'AS_REPRESENTED' or abs(result['descriptors']['MW'] - 46.069) > 0.002:
        raise RuntimeError('CPU example identity or molecular weight differs')
    args.output.mkdir(parents=True, exist_ok=False)
    svg = result.pop('svg')
    (args.output / 'ethanol.svg').write_text(svg, encoding='utf8')
    (args.output / 'identity.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    print(result['id'], result['identity']['full_inchikey'], result['descriptors']['MW'], 'Da')


if __name__ == '__main__':
    main()

