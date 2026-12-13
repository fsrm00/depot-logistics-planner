"""Read a fresh CAD export using the retained DXF inventory code."""
import argparse
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'skills/warehouse-map-import/scripts'))


def safe_expand_layers(dxf_path, max_block_entities=300, max_layer_entities=4000):
    """Select layers whose model-space INSERTs expand cleanly without giant mechanical assemblies."""
    import ezdxf

    doc = ezdxf.readfile(dxf_path)
    counts = {}

    def block_size(name, stack=()):
        key = name.casefold()
        if key in counts:
            return counts[key]
        if key in stack or len(stack) >= 32:
            return 0
        block = doc.blocks.get(name)
        if block is None or block.block.is_xref or block.block.is_xref_overlay:
            return max_block_entities + 1
        total = 0
        next_stack = (*stack, key)
        for child in block:
            if child.dxftype() == 'INSERT':
                total += 1 + block_size(child.dxf.name, next_stack)
            else:
                total += 1
            if total > max_block_entities:
                break
        counts[key] = total
        return total

    per_layer = {}
    blocked_layers = set()
    for entity in doc.modelspace():
        if entity.dxftype() != 'INSERT':
            continue
        layer = entity.dxf.layer
        size = max_block_entities + 1 if entity.has_extension_dict else block_size(entity.dxf.name)
        copies = getattr(entity, 'mcount', 1) or 1
        if size <= 0 or size > max_block_entities:
            blocked_layers.add(layer)
            continue
        per_layer[layer] = per_layer.get(layer, 0) + size * copies
    return {layer for layer, total in per_layer.items() if layer not in blocked_layers and total <= max_layer_entities}


def main():
    from cad_dxf_inventory import read_inventory
    from cad_inventory import write_json
    parser=argparse.ArgumentParser()
    for name in ('source','dxf','config','output'):
        parser.add_argument('--'+name,type=Path,required=True)
    args=parser.parse_args()
    config=json.loads(args.config.read_text(encoding='utf-8-sig'))
    selected=set(config.get('selected_layers',[]))
    if config:
        inventory=read_inventory(args.source,args.dxf,selected,set(config.get('expanded_layers',[])),
            config.get('curve_flattening_source_units',.1),set(config.get('traced_hatch_layers',[])))
    else:
        expand=safe_expand_layers(args.dxf)
        inventory=read_inventory(args.source,args.dxf,set(),expand,.1)
    write_json(args.output,inventory)
    print(json.dumps(dict(entities=len(inventory['entities']),layers=len(inventory['layers']),coverage=inventory['capture']['coverage']),ensure_ascii=False))


if __name__=='__main__':
    main()
