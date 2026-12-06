"""Three graduated settings on the swept Aurora Band shoulder."""

from math import sqrt

from bpy import context


_LAYOUT = [(-0.68, 0.54), (0.0, 0.68), (0.68, 0.54)]


def build(args, metal, band, radius, setting_offset, appearance, *, create_stone_setting, gemstone_material):
    count = args.count or 3
    gems = args.stone_gems or []
    if count != 3 or len(gems) != 3:
        raise ValueError("Aurora Band requires exactly three ordered gemstone selections.")
    for index, (gem_name, (position, scale)) in enumerate(zip(gems, _LAYOUT)):
        stone = gemstone_material(gem_name, args.color, appearance, index)
        center_x = position * args.gem_size
        surface_height = sqrt(max(0.0, radius ** 2 - center_x ** 2)) + args.band_width / 2
        girdle_height = surface_height + 1.0
        before = set(context.scene.objects)
        create_stone_setting(
            metal, stone, args.shape, args.gem_size * scale, center_x,
            args.prongs, f"aurora-stone-{index + 1}",
            girdle_height=girdle_height, surface_height=surface_height, tilt_degrees=0,
        )
