---
name: add-lead-sheets
description: Add songs to the owner's Lead Sheets app from just their names. Use when they ask to transcribe a song, make a lead sheet or sheet music, add songs or an artist to their music library, make a folder of songs (such as "create a folder for Radiohead and transcribe these songs"), import notation, or redo or correct a song made this way.
---

# Add songs

One command finds the recording, transcribes it twice on this Mac, writes a lead
sheet in the owner's style, checks it, and saves it in the app:

```sh
~/.lead-sheets/bin/lead-sheets songs add --folder "Radiohead" --artist "Radiohead" "Reckoner" "Nude"
```

**Asking for a song is the permission to save it.** Don't ask before finding,
transcribing, saving, or saving a better version. The app keeps every version in
History, so a save can be undone. Ask only when you cannot tell which song is meant.

Each song takes about 5 to 8 minutes, one at a time. Start the command in the
background, tell the owner what is running, and report when it ends.

## Choose the options

| The owner says | Use |
| --- | --- |
| several artists, or no `--artist` | `"Artist - Title"` for each song |
| "full sheet music", "piano part", "both hands" | `--full` (adds a playable left hand built from the chords; it is an arrangement, not a transcription of the piano) |
| a jazz tune, instrumental, "the sax line" | `--instrumental` |
| a folder inside a folder | `--folder "Rock > Radiohead"` |
| a certain version, a link, or their own file | `--url`, or `--audio path` |
| "write it all out", "no repeats" | `--no-repeats` |
| "do that one again", "redo it" | `--again --replace` |

Running the same command again is safe. Finished songs are skipped, and stopped
ones carry on from their last finished step.

## Then revise it

The first version is saved as soon as it is made. Improve each song before you
call it done:

1. `~/.lead-sheets/bin/lead-sheets songs show <name>` prints the music as ABC, where it came from, and the bars
   where the two hearings disagree.
2. Look up the song's chords, key and form in two or more sources online. Use them
   as evidence about facts: the key, the changes, the order of sections, where a
   2/4 bar really is. Don't copy a published arrangement or lyrics.
3. Fix what the evidence supports, starting with the disagreeing and odd-length
   bars: wrong or missing chords, chords on the wrong beat, a slipped barline,
   section names, phrases that should be a repeat. Fix melody notes only when a
   repeat of the phrase or the chord shows what was meant. Never invent a part.
4. Edit `song.abc` in the folder that `show` prints, then run
   `~/.lead-sheets/bin/lead-sheets songs save <name> --note "Fixed the bridge chords"`. It refuses music that does
   not add up and names the bar.

When the hearings disagree about how long a passage lasts, transcribe just those 30 to 45 seconds with
`--audio` and `--no-save`: a short excerpt often settles the barlines.

If you cannot settle a bar, leave what was heard and tell the owner which bar it is.

The owner's style: melody and chord symbols on one staff, sections labeled, repeats with
first and second endings, chords spelled for the key and printed only when they
change, eighths over dense sixteenths, no fingerings, lyrics only when the owner supplies them, no reharmonizing.

## Existing notation

- MusicXML, MXL, MEI or this ABC: `~/.lead-sheets/bin/lead-sheets songs import file --title "..." --artist "..." --folder "..."`.
  From the web, import only public-domain or openly licensed scores. Anything the owner supplies is fine.
- A PDF or photo the owner supplies: read it, write the ABC yourself, and import that.

## The ABC it reads

One voice, or `V:RH` and `V:LH`. `P:Verse` names a section, `"Am7/G"` a chord. `|:`, `:|`,
`[1`, `[2`, ties, `(3` triplets, `[CEG]` stacked notes, `[M:2/4]` and `[K:Eb]` changes.
Accidentals last to the barline in every octave. Lyrics go on a `w:` line under the notes: a syllable
per written note, `sun- shine` inside a word, `_` to hold, `*` to skip a note, `|` for the next bar. They print
small and grey. Use only words the owner pasted or a public-domain text; never look up or recall lyrics. Repeats with
different words read best written out. Not supported: grace notes, fingerings.

## When something fails

Songs that could not be saved are kept. `~/.lead-sheets/bin/lead-sheets songs save` with no name retries them all.
`~/.lead-sheets/bin/lead-sheets songs list` shows every song and any problem. "Already in the library" means the owner has his own copy: use
`--replace` only if he asked to redo that song, since it goes on top of his edits.

## Report back

Lead with what is in the app and the folder. Then name the bars worth a listen. Say the notes
were heard by a model, and don't claim a song is exact unless someone compared it by ear.
