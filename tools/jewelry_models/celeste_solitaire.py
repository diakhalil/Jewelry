"""Single elevated center-stone setting for the Celeste Solitaire ring."""


def build(args, metal, band, radius, setting_offset, appearance, *, create_stone_setting, gemstone_material):
    stone = gemstone_material(args.gem, args.color, appearance, 0)
    surface_height = radius + args.band_width / 2
    create_stone_setting(
        metal, stone, args.shape, args.gem_size, 0.0, args.prongs, "celeste-center",
        girdle_height=surface_height + 1.0, surface_height=surface_height, tilt_degrees=0,
    )
