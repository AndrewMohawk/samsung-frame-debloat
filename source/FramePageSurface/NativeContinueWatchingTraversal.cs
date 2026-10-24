using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text.Json;
using System.Text.Json.Nodes;
using Tizen.TV.Service.ViewPlugin.Page;
using Tizen.TV.Service.ViewPlugin.Common;

namespace Frame.PageSurface;

internal static class NativeContinueWatchingTraversal
{
    internal static IReadOnlyList<Tile> ExtractOrdered(MultiViewModel vm)
    {
        if (vm == null) return Array.Empty<Tile>();

        IReadOnlyList<IReadOnlyList<TileViewModel>> top =
            ((ListViewModel)vm).GetDataList();
        if (!TryFindUniqueExact(top,
            "d/continuewatchrow", "d/continuewatchrow",
            out TileViewModel rowViewModel,
            out int groupIndex,
            out int itemIndex))
        {
            return Array.Empty<Tile>();
        }

        Tile row = rowViewModel.Tile;
        MultiLayerViewModel layerModel = vm.GetLayerViewModel(row);
        if (layerModel == null)
        {
            vm.SetParentTile(row, groupIndex, itemIndex);
            layerModel = vm.GetLayerViewModel(row);
            if (layerModel == null) return Array.Empty<Tile>();
        }

        ListViewModel rowModel = (ListViewModel)layerModel;
        IReadOnlyList<TileViewModel> groups = rowModel.GetGroupList();
        IReadOnlyList<IReadOnlyList<TileViewModel>> data = rowModel.GetDataList();
        if (groups == null || data == null || groups.Count != data.Count)
            return Array.Empty<Tile>();

        int layerIndex = -1;
        for (int i = 0; i < groups.Count; i++)
        {
            Tile group = groups[i]?.Tile;
            if (!Exact(group, "d/continuewatchrow.layer", "d/continuewatchrow.layer"))
                continue;
            if (layerIndex >= 0) return Array.Empty<Tile>();
            layerIndex = i;
        }
        if (layerIndex < 0) return Array.Empty<Tile>();

        IReadOnlyList<TileViewModel> ordered = data[layerIndex];
        if (ordered == null) return Array.Empty<Tile>();
        var result = new List<Tile>(Math.Min(5, ordered.Count));
        for (int i = 0; i < ordered.Count && result.Count < 5; i++)
        {
            Tile tile = ordered[i]?.Tile;
            if (NativeActionBinding.IsValidContinueWatching(tile)) result.Add(tile);
        }
        return result;
    }

    internal static bool TryReadPresentation(
        Tile candidate,
        out ContinueWatchingPresentation presentation)
    {
        presentation = null;
        if (!NativeActionBinding.IsValidContinueWatching(candidate)) return false;

        try
        {
            var entity = candidate.ViewPluginEntity;
            JsonObject root = JsonNode.Parse(entity.CurrentElement.UIJson) as JsonObject;
            if (root == null) return false;
            JsonObject detail = root["content_detail"] as JsonObject;
            JsonObject extension = root["extension"] as JsonObject;

            string contentTitle = JsonText(detail?["content_title"]);
            string programTitle = JsonText(detail?["program_title"]);
            string displayTitle = !String.IsNullOrWhiteSpace(contentTitle)
                ? contentTitle
                : (!String.IsNullOrWhiteSpace(programTitle)
                    ? programTitle
                    : JsonText(root["title"]));

            string appName = String.Empty;
            if (detail?["app_name_list"] is JsonArray appNames && appNames.Count > 0)
                appName = JsonText(appNames[0]);

            int duration = NonNegativeInt(extension?["duration"]);
            int playback = NonNegativeInt(extension?["playback"]);
            int remaining = Math.Max(0, duration - playback);

            string focusedRaw = JsonText(root["focused_icon"]);
            string unfocusedRaw = JsonText(root["unfocused_icon"]);
            string focusedLocal = focusedRaw;
            string unfocusedLocal = unfocusedRaw;
            try
            {
                ResourceManager.GetInstance().GetLocalPath(
                    entity,
                    focusedRaw,
                    unfocusedRaw,
                    out string resolvedFocused,
                    out string resolvedUnfocused);
                if (!String.IsNullOrWhiteSpace(resolvedFocused))
                    focusedLocal = resolvedFocused;
                if (!String.IsNullOrWhiteSpace(resolvedUnfocused))
                    unfocusedLocal = resolvedUnfocused;
            }
            catch
            {
                // Absolute paths and remote URLs remain valid NUI resources.
                // Resolution failure must not discard otherwise valid metadata.
            }

            presentation = new ContinueWatchingPresentation(
                displayTitle,
                programTitle,
                appName,
                focusedLocal ?? String.Empty,
                unfocusedLocal ?? String.Empty,
                duration,
                playback,
                remaining);
            return true;
        }
        catch
        {
            // External content metadata is optional. The Cinema surface keeps
            // a deterministic static hero when a tile is incomplete or stale.
            presentation = null;
            return false;
        }
    }

    private static string JsonText(JsonNode token)
    {
        return token?.ToString() ?? String.Empty;
    }

    private static int NonNegativeInt(JsonNode token)
    {
        if (Int32.TryParse(JsonText(token), NumberStyles.Integer,
            CultureInfo.InvariantCulture, out int value))
        {
            return Math.Max(0, value);
        }
        return 0;
    }

    private static bool TryFindUniqueExact(
        IReadOnlyList<IReadOnlyList<TileViewModel>> data,
        string classId,
        string id,
        out TileViewModel match,
        out int groupIndex,
        out int itemIndex)
    {
        match = null;
        groupIndex = -1;
        itemIndex = -1;
        if (data == null) return false;

        for (int i = 0; i < data.Count; i++)
        {
            IReadOnlyList<TileViewModel> row = data[i];
            if (row == null) continue;
            for (int j = 0; j < row.Count; j++)
            {
                TileViewModel candidate = row[j];
                Tile tile = candidate?.Tile;
                if (!Exact(tile, classId, id)) continue;
                if (match != null)
                {
                    match = null;
                    groupIndex = -1;
                    itemIndex = -1;
                    return false;
                }
                match = candidate;
                groupIndex = i;
                itemIndex = j;
            }
        }
        return match != null;
    }

    private static bool Exact(Tile tile, string classId, string id) =>
        tile != null &&
        String.Equals(tile.ClassID, classId, StringComparison.Ordinal) &&
        String.Equals(tile.ID, id, StringComparison.Ordinal);
}

internal sealed class ContinueWatchingPresentation
{
    internal ContinueWatchingPresentation(
        string displayTitle,
        string programTitle,
        string appName,
        string focusedArtworkPath,
        string unfocusedArtworkPath,
        int durationSeconds,
        int playbackSeconds,
        int remainingSeconds)
    {
        DisplayTitle = displayTitle ?? String.Empty;
        ProgramTitle = programTitle ?? String.Empty;
        AppName = appName ?? String.Empty;
        FocusedArtworkPath = focusedArtworkPath ?? String.Empty;
        UnfocusedArtworkPath = unfocusedArtworkPath ?? String.Empty;
        DurationSeconds = durationSeconds;
        PlaybackSeconds = playbackSeconds;
        RemainingSeconds = remainingSeconds;
    }

    internal string DisplayTitle { get; }
    internal string ProgramTitle { get; }
    internal string AppName { get; }
    internal string FocusedArtworkPath { get; }
    internal string UnfocusedArtworkPath { get; }
    internal int DurationSeconds { get; }
    internal int PlaybackSeconds { get; }
    internal int RemainingSeconds { get; }

    internal string ArtworkPath => !String.IsNullOrWhiteSpace(FocusedArtworkPath)
        ? FocusedArtworkPath
        : UnfocusedArtworkPath;

    internal float ProgressFraction
    {
        get
        {
            if (DurationSeconds <= 0) return 0f;
            return Math.Max(0f, Math.Min(1f,
                PlaybackSeconds / (float)DurationSeconds));
        }
    }
}
