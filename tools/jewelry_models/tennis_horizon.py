"""A customer-sized row of stones across the Tennis Horizon upper arc."""


def build(args, metal, band, radius, appearance, *, create_tennis_setting, gemstone_material, repeat_tennis_setting):
    stone = gemstone_material(args.gem, args.color, appearance, 0)
    create_tennis_setting(
        metal, stone, args.shape, args.gem_size, args.prongs, "tennis-prototype"
    )
    count = args.count
    if count not in {4, 5, 6, 7, 8}:
        raise ValueError("Tennis Horizon requires a customer-selected count from 4 through 8.")
    repeat_tennis_setting(band, radius, count, args.band_width)
