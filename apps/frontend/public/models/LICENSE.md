# 3D model credits

## amr-rover.glb

| Field | Value |
|---|---|
| Model | "Rover" (low-poly wheeled rover) |
| Author | Quaternius (https://quaternius.com/) |
| Licence | CC0 1.0 Universal (public domain dedication), https://creativecommons.org/publicdomain/zero/1.0/ |
| Source page | https://poly.pizza/m/tzOLXetacM (licence shown there: "Public Domain (CC0)", "CC0 1.0"; uploaded 2023-03-13) |
| Origin pack | Most likely Quaternius's "Ultimate Space Kit" (https://quaternius.com/packs/ultimatespacekit.html, released March 2023, licence "CC0"). The Poly Pizza page does not name the pack, so this link is an inference from the author and the date. |
| File downloaded | https://static.poly.pizza/7992e6b4-8add-45a9-86fd-f208237d293c.glb |
| Downloaded on | 2026-12-14 |
| Size | 331,288 bytes (5,242 triangles, one 5 KB PNG texture atlas, no skin, no animation, no glTF extension) |
| SHA-256 | ad5eb17a05507f02404ab4760067df6f316d1ab2b0fadb7d2ade2c0c6afb4d12 |
| Changes | None. The file is served as downloaded. The 3D view scales it uniformly to a 1.3 m length and turns its +z (front) onto the robot heading at runtime (`src/fleet3d/RobotModel.tsx`). |

CC0 needs no attribution. The credit is kept here anyway, so the source can be checked.

The model is a stylised, fictional vehicle. It does not depict any real robot vendor's product or brand.
The file is about 10 % over the 300 KB target set for this asset. It could not be shrunk without installing a glTF tool, so it was kept as is.

## Warehouse scenery (added 2026-12-15)

All files below are CC0 1.0 Universal (public domain dedication, https://creativecommons.org/publicdomain/zero/1.0/), shown on each source page as "CC0 1.0". They were downloaded from Poly Pizza on 2026-12-15 and are served unmodified. The 3D view scales and places them at runtime (`src/fleet3d/WarehouseScenery.tsx`). None of them shows a brand.

| File | Model | Author | Source page (licence shown there) | Uploaded | File downloaded | Bytes | SHA-256 |
|---|---|---|---|---|---|---|---|
| pallet.glb | "Pallet" | Quaternius | https://poly.pizza/m/cUAsYHDqfD | 2022-12-16 | https://static.poly.pizza/e2109848-da3e-41c0-a96f-4471e91f78d9.glb | 10,264 | b773bbfe85743cd14ccb95b46219d99781b6f402babcc4a7a25f4179232ba1d5 |
| carton.glb | "Cardboard Boxes" (one box) | Quaternius | https://poly.pizza/m/bs6ikOeTrR | 2022-12-16 | https://static.poly.pizza/bc840809-78e7-4111-bd38-73151ee20c4a.glb | 7,532 | ba42dff065e8044341527486c24150c743551abb2bfd36ca87c2079210588894 |
| carton-stack.glb | "Cardboard Boxes" (a stack) | Quaternius | https://poly.pizza/m/V9KbWC8Vd6 | 2022-12-16 | https://static.poly.pizza/0ecf2159-df40-4397-ad80-b832b3b82b19.glb | 25,280 | e716bfdcff06b26eb365b69aa771b3fa36a13ea0784e00c40f7be58121e68d79 |
| shelf.glb | "Shelf Tall" | Quaternius | https://poly.pizza/m/TDgvIuorcX | 2022-06-21 | https://static.poly.pizza/511a3bba-fe26-475d-8a1b-0307e929d5a1.glb | 29,224 | e57a99b889abb509aee0773adac4a3d6cbddca742f0f7fad614a06408200bb29 |
| ceiling-light.glb | "Light Ceiling" | Quaternius | https://poly.pizza/m/S3HkX8iTl2 | 2021-10-03 | https://static.poly.pizza/9c07c95e-c245-4db4-80eb-702fef5045ae.glb | 10,312 | 6beb5d0886af85f41bb375176879b97f4b1032e2049fe3cabec319b105c0fb38 |
| roof-truss.glb | "Metal Support" | Quaternius | https://poly.pizza/m/ZyUjmgnTyw | 2023-03-13 | https://static.poly.pizza/651cbeb0-9b5b-41d0-8be1-43dcd7f053a2.glb | 29,032 | 083a06dfcbaf200f2658fdf1ba319e9daf96b78c1015ffcd6399dfc8e4b9b04b |
| dock-door-frame.glb | "Wall Doorway Wide" | Kenney (https://kenney.nl/) | https://poly.pizza/m/BMFFamJygP | 2024-06-23 | https://static.poly.pizza/4466302e-aa49-426e-ad87-724d3bbe1410.glb | 15,280 | 39b0baf9f59b5a531db57c7f4e16d1a3d3dd51fafb05adb82e0602a47ecb34c1 |
| traffic-cone.glb | "Traffic Cone" | Quaternius | https://poly.pizza/m/lAx8JytxGD | 2022-12-16 | https://static.poly.pizza/4e13551a-b2fb-4117-9b57-22b2b7db394e.glb | 8,280 | 70fd5c97f107914f96dfa3f197041c910c0a441ec43dc2f9db07967c3761afa2 |

Total: 135,204 bytes. The pallet racking (uprights and beams), the walls, the roller shutters, the floor markings, the chargers and the concrete and hatch textures are generated in code, not downloaded. No CC0 model of pallet racking or of a roller shutter was found.
