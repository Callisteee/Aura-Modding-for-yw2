# Aura Yo-kai

**Aura Yo-kai is a tool that lets you give an aura to any Yo-kai in Yo-kai Watch 2 and install it directly into `yw2_a.fa`.**

Created by Calliste

## Requirements

- Windows
- [Python](https://www.python.org/downloads/) 3.10 or newer (tick "Add python.exe to PATH" when installing)
- `numpy`, installed automatically on first launch
- About 1 GB of free space

## How to use

1. Run `Aura_Yo-kai.bat`
2. Choose the Yo-kai `.xc` file (example: `y152000_p00.xc`)
3. Choose the `.fa` file (`yw2_a.fa`)
4. Pick the aura color
5. Set the aura size
6. Set the aura opacity
7. Click **Install into the .fa**

## Settings

| Setting | Range | Default | Effect |
|---|---|---|---|
| Color | any | `#ffda8e` | Color of the aura |
| Size | 50% to 200% | 100% | 100% fits the Yo-kai's body |
| Opacity | 5% to 200% | 70% | Lower is more transparent. Above 100%, the edges get denser |

The size and opacity are limited on purpose. You can change the limits in the code if needed, but the result may not look good.

## Good to know

- The `.xc` and its aura are installed directly into your `.fa`
- The original `.fa` is kept next to it as `yw2_a.fa.bak`
- Do it again with other Yo-kai: the auras add up
- Do it again with the same Yo-kai: the new aura replaces the old one
- To undo everything: delete `yw2_a.fa` and rename `yw2_a.fa.bak` to `yw2_a.fa`

## Compatibility

| Yo-kai Watch 2 version | Region | Status |
|---|---|---|
| Psychic Specters | Europe | Tested |
| Psychic Specters | America | May work, not tested |
| Bony Spirits | Europe, America | May work, not tested |
| Fleshy Souls | Europe, America | May work, not tested |
| Ganso, Honke, Shin'uchi | Japan | May work, not tested |

**Not compatible:**

- Any other Yo-kai Watch game (1, 3, Blasters, Blasters 2...)
- Game files other than the `.fa` (`.cia`, `.3ds`, `.cxi`...)
