using System;
using System.Collections.Generic;
using System.Text.Json.Nodes;
using Tizen.TV.Service.ViewPlugin.Page;
using Tizen.TV.Service.ViewPlugin.Common;

namespace Frame.PageSurface;

internal static class NativeAppTraversal
{
    internal static NativeLauncherSnapshot ExtractLauncher(
        MultiViewModel vm,
        int maximumCount)
    {
        IReadOnlyList<TileViewModel> ordered = GetOrderedLauncherLeaves(vm);
        if (ordered == null) return NativeLauncherSnapshot.Empty;

        int capacity = Math.Max(0, maximumCount);
        var apps = new List<Tile>(Math.Min(capacity, ordered.Count));
        Tile liveTv = null;
        bool duplicateLiveTv = false;
        for (int i = 0; i < ordered.Count; i++)
        {
            Tile tile = ordered[i]?.Tile;
            if (NativeActionBinding.IsValidLiveTv(tile))
            {
                if (liveTv != null || duplicateLiveTv)
                {
                    liveTv = null;
                    duplicateLiveTv = true;
                }
                else
                {
                    liveTv = tile;
                }
            }
            if (apps.Count < capacity && NativeActionBinding.IsValidApp(tile))
                apps.Add(tile);
        }
        return new NativeLauncherSnapshot(liveTv, apps);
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
        presentation = null;
        if (!NativeActionBinding.IsValidApp(candidate)) return false;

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

    internal static bool TryReadLiveTvTitle(
        Tile candidate,
        out string title)
    {
        title = String.Empty;
        if (!NativeActionBinding.IsValidLiveTv(candidate)) return false;

        try
        {
            JsonObject root = JsonNode.Parse(
                candidate.ViewPluginEntity.CurrentElement.UIJson) as JsonObject;
            if (root == null) return false;

            title = FirstText(root, "title");
            if (String.IsNullOrWhiteSpace(title))
                title = FirstText(root["content_detail"] as JsonObject,
                    "content_title", "program_title");
            return !String.IsNullOrWhiteSpace(title);
        }
        catch
        {
            title = String.Empty;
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
        if (!TryFindUniqueExact(top, "d/launcher", "d/launcher",
            out TileViewModel launcherViewModel,
            out int groupIndex,
            out int itemIndex))
        {
            return null;
        }

        Tile launcher = launcherViewModel.Tile;
        MultiLayerViewModel launcherModel = vm.GetLayerViewModel(launcher);
        if (launcherModel == null)
        {
            vm.SetParentTile(launcher, groupIndex, itemIndex);
            launcherModel = vm.GetLayerViewModel(launcher);
            if (launcherModel == null) return null;
        }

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

internal sealed class NativeLauncherSnapshot
{
    internal static readonly NativeLauncherSnapshot Empty =
        new NativeLauncherSnapshot(null, Array.Empty<Tile>());

    internal NativeLauncherSnapshot(Tile liveTv, IReadOnlyList<Tile> apps)
    {
        LiveTv = liveTv;
        Apps = apps ?? Array.Empty<Tile>();
    }

    internal Tile LiveTv { get; }
    internal IReadOnlyList<Tile> Apps { get; }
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
