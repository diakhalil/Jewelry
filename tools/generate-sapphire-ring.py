"""Generate the SheCraft demo ring or a configured jewelry preview."""

import argparse
import json
import math
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Matrix, Vector

# Blender does not consistently add the executed script's directory to sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from jewelry_models import aurora_band, celeste_solitaire, tennis_horizon


OUTPUT = (
    Path(__file__).resolve().parents[1]
    / "FrontEnd/shecraft-frontend/public/models/gold-sapphire-ring.glb"
)
MM_TO_M = 0.001
METALS = {
    "gold": ("Yellow gold", (0.92, 0.68, 0.31)),
    "silver": ("Silver", (0.88, 0.91, 0.96)),
    "rose-gold": ("Rose gold", (0.91, 0.54, 0.46)),
}
GEMS = {
    "sapphire": ((0.018, 0.085, 0.48), 1.76),
    "ruby": ((0.48, 0.014, 0.055), 1.76),
    "emerald": ((0.024, 0.38, 0.15), 1.58),
    "diamond": ((0.88, 0.94, 1.0), 2.42),
}
DIAMOND_COLORS = {
    "white": (0.88, 0.94, 1.0),
    "pink": (0.85, 0.22, 0.48),
    "blue": (0.06, 0.28, 0.85),
    "yellow": (0.95, 0.70, 0.10),
    "green": (0.08, 0.65, 0.30),
}


def repeat_tennis_setting(band, radius, count, band_width_mm=2.0):
    """Fit the selected 4–8 stone row to the upper 142 degrees of the band."""
    prototype = [obj for obj in bpy.context.scene.objects if obj != band]
    if count not in {4, 5, 6, 7, 8}:
        raise ValueError("Tennis Horizon requires 4–8 stones.")
    # Keep the row compact on the crown so it reads as a close-set tennis arc.
    arc = math.radians(80)
    # Set the stones close together along a compact crown arc.
    girdle_radius = radius + band_width_mm / 2 + 0.25
    spacing_mm = arc * girdle_radius / (count - 1)
    # Larger stones read clearly in the embedded preview while remaining
    # close-set across the complete supported 4–8 stone range.
    scale = min(0.88, max(0.30, 1.12 * spacing_mm / 5.3))
    for index in range(count):
        angle = -arc / 2 + arc * index / max(1, count - 1)
        transform = (
            Matrix.Translation((
                math.sin(angle) * girdle_radius * MM_TO_M,
                0,
                math.cos(angle) * girdle_radius * MM_TO_M,
            ))
            @ Matrix.Scale(scale, 4)
            # Pivot the complete setting from the gemstone girdle so it sits on
            # the band instead of hovering above it.
            @ Matrix.Translation((0, 0, -12.56 * MM_TO_M))
        )
        for obj in prototype:
            copy = obj.copy()
            copy.data = obj.data
            copy.name = f"Tennis {index + 1} {obj.name}"
            bpy.context.collection.objects.link(copy)
            copy.matrix_world = transform @ obj.matrix_world
    for obj in prototype:
        bpy.data.objects.remove(obj, do_unlink=True)


def pbr_material(name, color, metallic, roughness, ior, transmission=0.0):
    material = bpy.data.materials.new(name)
    material.diffuse_color = (*color, 1)
    if material.node_tree is None:
        material.use_nodes = True
    shader = next(node for node in material.node_tree.nodes if node.type == "BSDF_PRINCIPLED")
    shader.inputs["Base Color"].default_value = (*color, 1)
    shader.inputs["Metallic"].default_value = metallic
    shader.inputs["Roughness"].default_value = roughness
    shader.inputs["IOR"].default_value = ior
    shader.inputs["Transmission Weight"].default_value = transmission
    if "Coat Weight" in shader.inputs:
        shader.inputs["Coat Weight"].default_value = 0.16 if transmission else 0.08
    if "Coat Roughness" in shader.inputs:
        shader.inputs["Coat Roughness"].default_value = 0.035
    return material


def create_mesh(name, vertices_mm, faces, material, smooth=False):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([tuple(value * MM_TO_M for value in point) for point in vertices_mm], [], faces)
    mesh.update()

    topology = bmesh.new()
    topology.from_mesh(mesh)
    bmesh.ops.recalc_face_normals(topology, faces=list(topology.faces))
    topology.to_mesh(mesh)
    topology.free()

    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    obj.data.materials.append(material)
    for face in mesh.polygons:
        face.use_smooth = smooth
    return obj


def create_torus(name, radius, radial_width, axial_width, material, *, height=0, upright=False, aurora_wave=False):
    sections, profile = 96, 16
    vertices, faces = [], []
    for section in range(sections):
        angle = math.tau * section / sections
        for step in range(profile):
            cross_angle = math.tau * step / profile
            offset = radius + radial_width * math.cos(cross_angle)
            x, y = offset * math.cos(angle), offset * math.sin(angle)
            depth = axial_width * math.sin(cross_angle)
            wave = 0.0
            if aurora_wave:
                from_top = angle - math.pi / 2
                wave = 1.25 * math.sin(2 * from_top) * max(0.0, math.cos(from_top)) ** 3
            vertices.append((x, depth, y + height + wave) if upright else (x, y, depth + height))
            next_section = (section + 1) % sections
            next_step = (step + 1) % profile
            faces.append((
                section * profile + step,
                next_section * profile + step,
                next_section * profile + next_step,
                section * profile + next_step,
            ))
    return create_mesh(name, vertices, faces, material, smooth=True)


def create_prong(index, start_mm, end_mm, material, stone_size_mm=5.3):
    start, end = Vector(start_mm) * MM_TO_M, Vector(end_mm) * MM_TO_M
    axis = end - start
    bpy.ops.mesh.primitive_cone_add(
        vertices=24,
    radius1=max(0.10, 0.21 * stone_size_mm / 5.3) * MM_TO_M,
    radius2=max(0.06, 0.11 * stone_size_mm / 5.3) * MM_TO_M,
        depth=axis.length,
        location=(start + end) / 2,
    )
    prong = bpy.context.object
    prong.name = f"Prong {index}"
    prong.rotation_euler = axis.to_track_quat("Z", "Y").to_euler()
    prong.data.materials.append(material)
    for face in prong.data.polygons:
        face.use_smooth = len(face.vertices) == 4

    bpy.ops.mesh.primitive_uv_sphere_add(
        segments=24, ring_count=12,
      radius=max(0.055, 0.085 * stone_size_mm / 5.3) * MM_TO_M,
        location=end,
    )
    tip = bpy.context.object
    tip.name = f"Prong tip {index}"
    tip.data.materials.append(material)
    for face in tip.data.polygons:
        face.use_smooth = True


def create_tennis_setting(metal, stone, shape, size_mm, prongs, suffix):
    """Create a low-set stone whose pavilion overlaps the band surface."""
    create_gem(stone, shape, size_mm, tennis=True)


def create_stone_setting(metal, stone, shape, size_mm, center_x, prongs, suffix, girdle_height=12.56, surface_height=10.0, tilt_degrees=28):
    """Build one proportioned gallery, faceted stone and prong basket."""
    before = set(bpy.context.scene.objects)
    radius = size_mm / 2
    rail_width = max(0.12, size_mm * 0.055)
    create_torus(
        f"Gallery rail {suffix}", radius * 0.9, rail_width, rail_width,
        metal, height=girdle_height - 0.72,
    ).location.x += center_x * MM_TO_M
    # Claws sit at the girdle edge. The former 0.78 radius put all four
    # princess-cut prongs inside the stone, so the setting looked bare.
    prong_radius = radius * (1.10 if shape == "princess" else 0.98)
    for index in range(prongs):
        angle = math.tau * index / prongs + math.pi / 4
        x, y = prong_radius * math.cos(angle), prong_radius * math.sin(angle)
        create_prong(
            f"{suffix}-{index + 1}",
            (center_x + x * 0.82, y * 0.82, surface_height - 0.10),
            (center_x + x, y, girdle_height + 0.40),
            metal,
            size_mm,
        )
    create_gem(stone, shape, size_mm, center_x, girdle_height=girdle_height)
    pivot = Vector((center_x, 0, girdle_height)) * MM_TO_M
    toward_viewer = Matrix.Rotation(math.radians(-tilt_degrees), 4, "X")
    tilt = Matrix.Translation(pivot) @ toward_viewer @ Matrix.Translation(-pivot)
    for obj in set(bpy.context.scene.objects) - before:
        obj.matrix_world = tilt @ obj.matrix_world


def gem_outline(shape, size_mm):
    radius = size_mm / 2
    if shape == "princess":
        clip = radius * 0.22
        return [(-radius + clip, -radius), (radius - clip, -radius),
                (radius, -radius + clip), (radius, radius - clip),
                (radius - clip, radius), (-radius + clip, radius),
                (-radius, radius - clip), (-radius, -radius + clip)]
    outline = []
    segments = 16 if shape == "round" else 24
    for index in range(segments):
        angle = math.tau * index / segments
        if shape == "oval":
            x, y = radius * 0.72 * math.cos(angle), radius * math.sin(angle)
        elif shape == "pear":
            x = radius * 0.82 * math.sin(angle) * (1 - 0.25 * math.cos(angle))
            y = radius * math.cos(angle)
        else:
            x, y = radius * math.cos(angle), radius * math.sin(angle)
        outline.append((x, y))
    return outline


def create_gem(material, shape="round", size_mm=5.3, center_x=0.0, tennis=False, girdle_height=12.56):
    outline = gem_outline(shape, size_mm)
    sides = len(outline)
    scale = size_mm / 5.3
    vertices, faces = [], []
    # Table, star facets, crown edge, girdle and pavilion facets. Each facet is
    # flat shaded so the selected cut catches the preview environment lighting.
    # A brilliant-style pavilion, girdle, crown break and table. Each band is
    # a distinct geometric plane; alternating facet tones keep the cut readable
    # in real-time glTF viewers without relying on path-traced refraction.
    crown_table = (0.46, 0.92 * scale)
    crown_break = (0.80, 0.40 * scale)
    girdle = (1.0, 0.0)
    lower_girdle = (0.88, -0.16 * scale)
    pavilion = (0.38, -0.78 * scale)
    rings = (crown_table, crown_break, girdle, lower_girdle, pavilion)
    for ring_scale, relative_height in rings:
        height = girdle_height + relative_height
        vertices.extend((center_x + x * ring_scale, y * ring_scale, height) for x, y in outline)

    culet = len(vertices)
    vertices.append((center_x, 0, girdle_height - 1.34 * scale))
    face_tones = []
    faces.append(tuple(range(sides)))  # polished table
    face_tones.append(0.88)
    for ring_index in range(len(rings) - 1):
        upper_start = ring_index * sides
        lower_start = (ring_index + 1) * sides
        for index in range(sides):
            following = (index + 1) % sides
            upper, upper_next = upper_start + index, upper_start + following
            lower, lower_next = lower_start + index, lower_start + following
            if ring_index == 2:
                faces.append((upper, upper_next, lower_next, lower))
                face_tones.append(0.68 if index % 2 else 0.92)
            else:
                faces.extend(((upper, upper_next, lower), (upper_next, lower_next, lower)))
                face_tones.extend((1.42 if index % 2 else 0.48, 0.62 if index % 2 else 1.18))

    pavilion_start = (len(rings) - 1) * sides
    for index in range(sides):
        following = (index + 1) % sides
        faces.append((pavilion_start + index, pavilion_start + following, culet))
        face_tones.append(0.46 if index % 2 else 1.28)
    gem = create_mesh(f"{shape.title()} {material.name.lower()}", vertices, faces, material)

    # Slightly different facet tones catch the environment strips in the browser
    # viewer, keeping transparent stones readable without painting a flat fill.
    base = tuple(material.diffuse_color[:3])
    facet_materials = []
    factors = (0.12, 0.25, 0.45, 0.75, 1.15, 1.65, 2.2)
    for index, factor in enumerate(factors):
        facet = material.copy()
        facet.name = f"{material.name} facet {index + 1}"
        color = tuple(min(1.0, channel * factor) for channel in base)
        facet.diffuse_color = (*color, 1)
        facet_shader = next(node for node in facet.node_tree.nodes if node.type == "BSDF_PRINCIPLED")
        facet_shader.inputs["Base Color"].default_value = (*color, 1)
        facet_materials.append(facet)
        gem.data.materials.append(facet)
    for polygon, tone in zip(gem.data.polygons, face_tones):
        polygon.material_index = 1 + min(
            range(len(factors)), key=lambda index: abs(factors[index] - tone),
        )
    return gem


def gemstone_material(gem_name, color_name, appearance, index):
    materials = (appearance or {}).get("gemstone_materials") or []
    if index < len(materials):
        return pbr_material(**materials[index])
    if index == 0 and (appearance or {}).get("gemstone_material"):
        return pbr_material(**appearance["gemstone_material"])
    color, ior = GEMS[gem_name]
    if color_name in DIAMOND_COLORS:
        color = DIAMOND_COLORS[color_name]
    transmission = 0.18 if gem_name == "diamond" else 0.07
    return pbr_material(
        gem_name.capitalize(), color, metallic=0, roughness=0.08, ior=ior, transmission=transmission
    )


def parse_stone_gems(value):
    """Accept JSON from the service and comma-separated values from PowerShell."""
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        parsed = [item.strip() for item in value.split(",") if item.strip()]
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        raise argparse.ArgumentTypeError("Stone gems must be a JSON string list or comma-separated names.")
    return parsed


def render_preview(path, radius):
    """Render a clean inspection image for reviewing a generated ring."""
    scene = bpy.context.scene
    radius_m = radius * MM_TO_M
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 1000
    scene.render.resolution_y = 760
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.film_transparent = False
    scene.view_settings.view_transform = "AgX"
    scene.world = bpy.data.worlds.new("SheCraft preview world")
    scene.world.use_nodes = True
    background = scene.world.node_tree.nodes.get("Background")
    background.inputs["Color"].default_value = (0.72, 0.70, 0.74, 1)
    background.inputs["Strength"].default_value = 0.05
    scene.view_settings.look = "AgX - Medium High Contrast"
    scene.view_settings.exposure = 0

    camera_data = bpy.data.cameras.new("SheCraft preview camera")
    camera = bpy.data.objects.new("SheCraft preview camera", camera_data)
    bpy.context.collection.objects.link(camera)
    camera.location = (radius_m * 2.0, -radius_m * 3.2, radius_m * 2.3)
    target = Vector((0, 0, 0))
    camera.rotation_euler = (target - camera.location).to_track_quat("-Z", "Y").to_euler()
    camera_data.type = "ORTHO"
    camera_data.ortho_scale = radius_m * 4.0
    camera_data.clip_start = 0.001
    camera_data.clip_end = 10
    scene.camera = camera

    for name, location, energy, size in (
        ("Key softbox", (-20, -25, 30), 0.08, 16),
        ("Fill softbox", (22, -8, 18), 0.04, 14),
        ("Rim softbox", (0, 22, 25), 0.10, 12),
    ):
        light_data = bpy.data.lights.new(name, "AREA")
        light_data.energy = energy
        light_data.shape = "DISK"
        light_data.size = size * MM_TO_M
        light = bpy.data.objects.new(name, light_data)
        bpy.context.collection.objects.link(light)
        light.location = tuple(value * MM_TO_M for value in location)
        light.rotation_euler = (target - light.location).to_track_quat("-Z", "Y").to_euler()

    path.parent.mkdir(parents=True, exist_ok=True)
    scene.render.filepath = str(path.resolve())
    bpy.ops.render.render(write_still=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=("ring", "bracelet"), default="ring")
    parser.add_argument("--metal", choices=METALS)
    parser.add_argument("--gem", choices=(*GEMS, "none"))
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--style", choices=("solitaire", "aurora", "tennis", "plain"))
    parser.add_argument("--color", choices=DIAMOND_COLORS, default="white")
    parser.add_argument("--count", type=int)
    parser.add_argument("--stone-gems", type=parse_stone_gems)
    parser.add_argument("--size", type=float)
    parser.add_argument("--diameter", type=float)
    parser.add_argument("--shape", choices=("round", "oval", "princess", "pear"), default="round")
    parser.add_argument("--gem-size", type=float, default=5.3)
    parser.add_argument("--band-width", type=float, default=2.0)
    parser.add_argument("--band-thickness", type=float, default=2.5)
    parser.add_argument("--prongs", type=int, choices=(4, 6), default=4)
    parser.add_argument("--appearance", type=json.loads)
    parser.add_argument("--preview-png", type=Path)
    custom_preview = "--" in sys.argv
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if custom_preview else [])
    if custom_preview and args.kind == "ring":
        if not all((args.metal, args.style, args.gem)):
            parser.error("Provide the customer's ring metal, style, and gemstone choice.")
    else:
        args.metal = args.metal or "gold"
        args.style = args.style or "solitaire"
    if args.style == "aurora" and args.count not in (None, 3):
        parser.error("Aurora Band has exactly three stones; the count is fixed by the style.")
    if args.style == "aurora" and args.stone_gems is not None and len(args.stone_gems) != 3:
        parser.error("Supply exactly three ordered gemstone selections for Aurora Band.")
    if args.style == "solitaire" and args.count not in (None, 1):
        parser.error("Celeste Solitaire has one center stone.")
    if args.style == "tennis" and args.count not in {4, 5, 6, 7, 8}:
        parser.error("Tennis Horizon requires a customer-selected count from 4 through 8.")
    if not 4 <= args.gem_size <= 12:
        parser.error("Gemstone size must be between 4 and 12 mm.")
    if not 1.5 <= args.band_width <= 8 or not 1 <= args.band_thickness <= 3.5:
        parser.error("Band width or thickness is outside the supported range.")
    if args.kind == "bracelet" and args.diameter is not None and not 50 <= args.diameter <= 80:
        parser.error("Bracelet inner diameter must be 50–80 mm.")
    if custom_preview and args.kind == "ring" and args.size is None and args.diameter is None:
        parser.error("Provide the customer's US ring size with --size or inner diameter with --diameter.")
    if args.kind == "ring" and args.diameter is not None and not 14 <= args.diameter <= 22.6:
        parser.error("Ring inner diameter must be between 14 and 22.6 mm.")
    if args.size is not None and (not 3 <= args.size <= 13 or args.size * 2 % 1):
        parser.error("Use a US ring size from 3 to 13, in half-size increments.")
    gem = args.gem or ("sapphire" if args.kind == "ring" else "none")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.unit_settings.system = "METRIC"
    bpy.context.scene.unit_settings.length_unit = "MILLIMETERS"

    metal_name, color = METALS[args.metal]
    if args.appearance:
        metal = pbr_material(**args.appearance["metal_material"])
        metal_name = metal.name
        print("Applying materials from the validated assembly plan", flush=True)
    else:
        metal = pbr_material(metal_name, color, metallic=0.86, roughness=0.22, ior=1.5)
    print(f"Building {args.kind} mesh and assigning {metal_name}", flush=True)
    if args.kind == "ring":
        radius = (args.diameter / 2 + 1) if args.diameter is not None else (
            9.5 if args.size is None else (11.63 + 0.8128 * args.size) / 2 + 1
        )
        band = create_torus("Gold band" if args.metal == "gold" else "Ring band", radius, args.band_width / 2, args.band_thickness / 2, metal, upright=True, aurora_wave=args.style == "aurora")
        setting_offset = radius - 9.5
    else:
        radius = (args.diameter if args.diameter is not None else 60) / 2 + 1.7
        band = create_torus("Bangle", radius, args.band_width / 2, args.band_thickness / 2, metal, upright=True)
        setting_offset = radius - 9.5

    if gem != "none" and args.style != "plain":
        print(f"Building the {args.style} design with the selected {args.shape} cut", flush=True)
        if args.style == "tennis":
            tennis_horizon.build(
                args, metal, band, radius, args.appearance, create_tennis_setting=create_tennis_setting,
                gemstone_material=gemstone_material, repeat_tennis_setting=repeat_tennis_setting,
            )
        elif args.style == "aurora":
            aurora_band.build(
                args, metal, band, radius, setting_offset, args.appearance,
                create_stone_setting=create_stone_setting, gemstone_material=gemstone_material,
            )
        else:
            celeste_solitaire.build(
                args, metal, band, radius, setting_offset, args.appearance,
                create_stone_setting=create_stone_setting, gemstone_material=gemstone_material,
            )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    status = bpy.ops.export_scene.gltf(filepath=str(args.output), export_format="GLB")
    if "FINISHED" not in status or not args.output.is_file():
        raise RuntimeError(f"GLB export failed: {status}")
    print(f"Exported {args.output.stat().st_size:,} bytes as GLB", flush=True)
    if args.preview_png:
        render_preview(args.preview_png, radius)
        print(f"Rendered preview to {args.preview_png}", flush=True)


if __name__ == "__main__":
    main()
