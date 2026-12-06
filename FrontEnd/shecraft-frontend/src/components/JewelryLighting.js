import { Environment, Lightformer } from "@react-three/drei";

export default function JewelryLighting() {
  return (
    <Environment resolution={256}>
      <Lightformer intensity={5} scale={[8, 2.5, 1]} position={[0, 4, 2]} />
      <Lightformer intensity={4} scale={[2, 6, 1]} position={[4, 1, 1]} />
      <Lightformer intensity={3.5} scale={[2, 6, 1]} position={[-4, 1, 1]} />
      <Lightformer intensity={3} scale={[7, 2, 1]} position={[0, -3, -2]} />
      <Lightformer intensity={2.5} scale={[5, 3, 1]} position={[0, 1, -5]} />
    </Environment>
  );
}
