using System;
using System.Text.Json.Nodes;
using Tizen.TV.Service.CoBA.Common;
using Tizen.TV.Service.ViewPlugin.Common;
using Tizen.TV.Service.ViewPlugin.Page;

namespace Frame.PageSurface;

internal enum NativeLeafKind
{
    WebAppLauncher,
    ContinueWatching,
    LiveTvLauncher
}

// A renderer-free copy of ViewPluginBase.OnSelected's CompCSFS branch. The
// binding keeps the validated model objects and emits the exact stock IPC tuple
// without ever creating a ViewPluginBase or allowing native pixels to paint.
internal sealed class NativeActionBinding : IDisposable
{
    private Tile tile;
    private CompCSFS component;
    private bool disposed;

    internal bool IsBound => !disposed && tile != null && component != null;

    internal bool Bind(Tile candidate, NativeLeafKind candidateKind)
    {
        bool valid = candidateKind switch
        {
            NativeLeafKind.WebAppLauncher => IsValidApp(candidate),
            NativeLeafKind.ContinueWatching => IsValidContinueWatching(candidate),
            NativeLeafKind.LiveTvLauncher => IsValidLiveTv(candidate),
            _ => false
        };
        CompCSFS csfs = candidate?.ViewPluginEntity as CompCSFS;
        if (disposed || !valid || csfs == null ||
            String.IsNullOrWhiteSpace(csfs.UID) ||
            String.IsNullOrWhiteSpace(csfs.BPID))
        {
            Unbind();
            return false;
        }

        tile = candidate;
        component = csfs;
        return true;
    }

    internal bool Select()
    {
        if (!IsBound) return false;
        try
        {
            // ViewPluginBase reparses parent_id for every selection and sends
            // an empty value when the current element has no parent.
            string parentComponentId = ReadParentComponentId(
                component.CurrentElement?.UIJson);

            Singleton<IPCManager>.GetInstance().SendOnSelected(
                component.UID,
                component.BPID,
                component.ID,
                component.ElementIndex,
                parentComponentId);
            return true;
        }
        catch
        {
            return false;
        }
    }

    internal void Unbind()
    {
        tile = null;
        component = null;
    }

    public void Dispose()
    {
        if (disposed) return;
        Unbind();
        disposed = true;
    }

    internal static bool IsValidApp(Tile candidate)
    {
        return IsValidLeaf(candidate, "d/webapp", "WebAppLauncher");
    }

    internal static bool IsValidContinueWatching(Tile candidate)
    {
        return IsValidLeaf(candidate, "d/continuewatchrow.layer.tile",
            "VPCBContinueWatching");
    }

    internal static bool IsValidLiveTv(Tile candidate)
    {
        return IsValidLeaf(candidate, "s/livetv", "IconTitleLauncher") &&
            String.Equals(candidate.InstanceID, "RF", StringComparison.Ordinal) &&
            String.Equals(candidate.ID, "s/livetv@RF", StringComparison.Ordinal);
    }

    private static bool IsValidLeaf(
        Tile candidate,
        string leafClass,
        string rendererType)
    {
        if (candidate == null || !candidate.IsVisible() ||
            String.IsNullOrEmpty(candidate.InstanceID) ||
            candidate.ViewPluginEntity is not CompCSFS ||
            candidate.CurrentElement == null ||
            candidate.ViewPluginEntity.CurrentElement == null ||
            String.IsNullOrWhiteSpace(
                candidate.ViewPluginEntity.CurrentElement.UIJson))
            return false;

        return String.Equals(candidate.ClassID, leafClass,
                StringComparison.Ordinal) &&
            String.Equals(candidate.ID, leafClass + "@" + candidate.InstanceID,
                StringComparison.Ordinal) &&
            String.Equals(new TileViewModel(candidate).Type,
                rendererType, StringComparison.Ordinal) &&
            String.Equals(candidate.ViewPluginEntity.ID,
                candidate.ID, StringComparison.Ordinal) &&
            String.Equals(candidate.ViewPluginEntity.ClassID,
                candidate.ClassID, StringComparison.Ordinal) &&
            String.Equals(candidate.ViewPluginEntity.InstanceID,
                candidate.InstanceID, StringComparison.Ordinal);
    }

    private static string ReadParentComponentId(string uiJson)
    {
        if (String.IsNullOrWhiteSpace(uiJson)) return String.Empty;
        try
        {
            JsonObject root = JsonNode.Parse(uiJson) as JsonObject;
            return root?["parent_id"]?.ToString() ?? String.Empty;
        }
        catch
        {
            return String.Empty;
        }
    }
}
