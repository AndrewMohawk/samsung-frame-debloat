using System;
using System.Collections.Generic;
using System.Text.Json.Nodes;
using Tizen.TV.Service.ViewPlugin.Page;
using Tizen.TV.Service.ViewPlugin.Common;

namespace Frame.PageSurface;

internal static class NativeAppTraversal
{
    internal static IReadOnlyList<Tile> ExtractOrdered(MultiViewModel vm)
    {
        IReadOnlyList<TileViewModel> ordered = GetOrderedLauncherLeaves(vm);
        if (ordered == null) return Array.Empty<Tile>();
        var result = new List<Tile>(Math.Min(5, ordered.Count));
        for (int i = 0; i < ordered.Count && result.Count < 5; i++)
        {
            Tile tile = ordered[i]?.Tile;
            if (NativeActionBinding.IsValidApp(tile)) result.Add(tile);
        }
        return result;
    }

    internal static Tile ExtractExactLiveTv(MultiViewModel vm)
    {
        IReadOnlyList<TileViewModel> ordered = GetOrderedLauncherLeaves(vm);
        if (ordered == null) return null;

        Tile match = null;
        for (int i = 0; i < ordered.Count; i++)
        {
            Tile candidate = ordered[i]?.Tile;
            if (!NativeActionBinding.IsValidLiveTv(candidate)) continue;
            if (match != null) return null;
            match = candidate;
        }
        return match;
    }

    internal static string ReadTitle(Tile candidate)
    {
        return TryReadPresentation(candidate, out NativeAppPresentation presentation)
            ? presentation.Title
            : String.Empty;
    }

    internal static bool TryReadPresentation(
        Tile candidate,
        out NativeAppPresentation presentation)
    {
        return TryReadPresentation(candidate, liveTv: false, out presentation);
    }

    internal static bool TryReadLiveTvPresentation(
        Tile candidate,
        out NativeAppPresentation presentation)
    {
        return TryReadPresentation(candidate, liveTv: true, out presentation);
    }

    private static bool TryReadPresentation(
        Tile candidate,
        bool liveTv,
        out NativeAppPresentation presentation)
    {
        presentation = null;
        bool valid = liveTv
            ? NativeActionBinding.IsValidLiveTv(candidate)
            : NativeActionBinding.IsValidApp(candidate);
        if (!valid) return false;

        try
        {
            JsonObject root = JsonNode.Parse(
                candidate.ViewPluginEntity.CurrentElement.UIJson) as JsonObject;
            if (root == null) return false;

            string title = FirstText(root, "title");
            if (String.IsNullOrWhiteSpace(title))
                title = FirstText(root["content_detail"] as JsonObject,
                    "content_title", "program_title");
            string subtitle = FirstText(root, "subTitle", "sub_title");
            string focusedRaw = FirstText(root,
                "icon", "focused_icon", "focusedIcon");
            string unfocusedRaw = FirstText(root,
                "unfocused_icon", "unfocusedIcon");
            string focusedLocal = focusedRaw;
            string unfocusedLocal = unfocusedRaw;
            try
            {
                ResourceManager.GetInstance().GetLocalPath(
                    candidate.ViewPluginEntity,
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
            }

            presentation = new NativeAppPresentation(
                title,
                subtitle,
                focusedLocal,
                unfocusedLocal);
            return !String.IsNullOrWhiteSpace(presentation.Title) ||
                !String.IsNullOrWhiteSpace(presentation.ArtworkPath);
        }
        catch
        {
            presentation = null;
            return false;
        }
    }

    private static string FirstText(JsonObject root, params string[] keys)
    {
        if (root == null) return String.Empty;
        for (int i = 0; i < keys.Length; i++)
        {
            string value = root[keys[i]]?.ToString();
            if (!String.IsNullOrWhiteSpace(value)) return value;
        }
        return String.Empty;
    }

    private static IReadOnlyList<TileViewModel> GetOrderedLauncherLeaves(
        MultiViewModel vm)
    {
        if (vm == null) return null;

        IReadOnlyList<IReadOnlyList<TileViewModel>> top =
            ((ListViewModel)vm).GetDataList();
        Tile launcher = UniqueExact(top, "d/launcher", "d/launcher");
        if (launcher == null) return null;

        MultiLayerViewModel launcherModel = vm.GetLayerViewModel(launcher);
        if (launcherModel == null) return null;

        ListViewModel rowModel = (ListViewModel)launcherModel;
        IReadOnlyList<TileViewModel> groups = rowModel.GetGroupList();
        IReadOnlyList<IReadOnlyList<TileViewModel>> data = rowModel.GetDataList();
        if (groups == null || data == null || groups.Count != data.Count)
            return null;

        int layerIndex = -1;
        for (int i = 0; i < groups.Count; i++)
        {
            Tile group = groups[i]?.Tile;
            if (!Exact(group, "d/launcher.layer", "d/launcher.layer")) continue;
            if (layerIndex >= 0) return null;
            layerIndex = i;
        }
        return layerIndex < 0 ? null : data[layerIndex];
    }

    private static Tile UniqueExact(
        IReadOnlyList<IReadOnlyList<TileViewModel>> data,
        string classId,
        string id)
    {
        if (data == null) return null;
        Tile match = null;
        for (int i = 0; i < data.Count; i++)
        {
            IReadOnlyList<TileViewModel> row = data[i];
            if (row == null) continue;
            for (int j = 0; j < row.Count; j++)
            {
                Tile tile = row[j]?.Tile;
                if (!Exact(tile, classId, id)) continue;
                if (match != null) return null;
                match = tile;
            }
        }
        return match;
    }

    private static bool Exact(Tile tile, string classId, string id) =>
        tile != null &&
        String.Equals(tile.ClassID, classId, StringComparison.Ordinal) &&
        String.Equals(tile.ID, id, StringComparison.Ordinal);
}

internal sealed class NativeAppPresentation
{
    internal NativeAppPresentation(
        string title,
        string subtitle,
        string focusedArtworkPath,
        string unfocusedArtworkPath)
    {
        Title = title ?? String.Empty;
        Subtitle = subtitle ?? String.Empty;
        FocusedArtworkPath = focusedArtworkPath ?? String.Empty;
        UnfocusedArtworkPath = unfocusedArtworkPath ?? String.Empty;
    }

    internal string Title { get; }
    internal string Subtitle { get; }
    internal string FocusedArtworkPath { get; }
    internal string UnfocusedArtworkPath { get; }

    internal string ArtworkPath => !String.IsNullOrWhiteSpace(FocusedArtworkPath)
        ? FocusedArtworkPath
        : UnfocusedArtworkPath;
}
